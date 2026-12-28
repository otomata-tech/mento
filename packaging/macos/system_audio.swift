// mento-system-audio: the system audio of a Mac (14.2 or later), without a virtual device.
//
//   swiftc -O -target arm64-apple-macos14.2 system_audio.swift -o mento-system-audio
//
// stdout: 16-bit mono little-endian samples at 48 kHz, in real time until it is closed; silence
// fills whatever the system does not deliver, so that the track stays aligned with the mic.
// stderr: one JSON line per event:
//   {"event":"heard"}             sound came through: the capture is allowed and works
//   {"event":"silent"}            nothing came through for SILENT_AFTER seconds, not even the probe
//   {"event":"error","text":"…"}  Core Audio refused a step; tried again every RETRY seconds
//
// A Core Audio process tap taps every process, read through a private aggregate device made of
// that tap alone. Apple documents no way to know whether the person allowed it, nor what a
// refused tap delivers. So it is measured: until something is heard, this program plays a tone
// at -80 dBFS, inaudible, that its own tap must hear.

import AVFoundation
import CoreAudio
import Foundation

let RATE = 48000.0
let TICK = 0.1  // seconds between two writes
let LATE = 0.3  // how late the system may deliver before silence takes its place
let RETRY = 5.0
let SILENT_AFTER = 10.0

struct Failure: Error { let text: String }

func check(_ status: OSStatus, _ step: String) throws {
    if status != noErr { throw Failure(text: "\(step): error \(status)") }
}

func report(_ event: String, _ text: String? = nil) {
    var line = ["event": event]
    line["text"] = text
    if let data = try? JSONSerialization.data(withJSONObject: line) {
        FileHandle.standardError.write(data + Data("\n".utf8))
    }
}

func now() -> Double { Double(DispatchTime.now().uptimeNanoseconds) / 1e9 }

/// The inaudible tone, played on the default output.
final class Probe {
    private let engine = AVAudioEngine()

    init() throws {
        let format = engine.outputNode.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else { throw Failure(text: "no audio output") }
        let step = 2 * Double.pi * 440 / format.sampleRate
        var phase = 0.0
        let tone = AVAudioSourceNode { _, _, frames, list in
            let buffers = UnsafeMutableAudioBufferListPointer(list)
            for i in 0..<Int(frames) {
                let value = Float(sin(phase) * 0.0001)
                phase += step
                if phase > 2 * Double.pi { phase -= 2 * Double.pi }
                for b in buffers {
                    let channels = Int(b.mNumberChannels)
                    if let p = b.mData?.assumingMemoryBound(to: Float.self) {
                        for c in 0..<channels { p[i * channels + c] = value }
                    }
                }
            }
            return noErr
        }
        engine.attach(tone)
        engine.connect(tone, to: engine.mainMixerNode, format: nil)
        try engine.start()
    }

    func stop() { engine.stop() }
}

/// The tap and its aggregate device. `deliver` gets 48 kHz mono samples on `queue`.
final class Tap {
    private var tap = AudioObjectID(kAudioObjectUnknown)
    private var device = AudioObjectID(kAudioObjectUnknown)
    private var proc: AudioDeviceIOProcID?

    init(queue: DispatchQueue, deliver: @escaping ([Float]) -> Void) throws {
        do {
            try open(queue, deliver)
        } catch {
            close()
            throw error
        }
    }

    private func open(_ queue: DispatchQueue, _ deliver: @escaping ([Float]) -> Void) throws {
        let description = CATapDescription(monoGlobalTapButExcludeProcesses: [])
        description.name = "mento"
        description.isPrivate = true
        description.muteBehavior = .unmuted
        try check(AudioHardwareCreateProcessTap(description, &tap), "tap")

        var address = AudioObjectPropertyAddress(
            mSelector: kAudioTapPropertyFormat, mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain)
        var asbd = AudioStreamBasicDescription()
        var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        try check(AudioObjectGetPropertyData(tap, &address, 0, nil, &size, &asbd), "tap format")
        guard let format = AVAudioFormat(streamDescription: &asbd),
              let target = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: RATE,
                                         channels: 1, interleaved: false),
              let converter = AVAudioConverter(from: format, to: target)
        else { throw Failure(text: "tap format not supported") }

        let aggregate: [String: Any] = [
            kAudioAggregateDeviceNameKey: "mento",
            kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            // No sub-device: a headset would add its microphone to the input
            kAudioAggregateDeviceTapListKey: [[
                kAudioSubTapUIDKey: description.uuid.uuidString,
                kAudioSubTapDriftCompensationKey: true,
            ] as [String: Any]],
        ]
        try check(AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &device), "aggregate device")

        let block: AudioDeviceIOBlock = { _, input, _, _, _ in
            guard let source = AVAudioPCMBuffer(pcmFormat: format, bufferListNoCopy: input, deallocator: nil),
                  source.frameLength > 0 else { return }
            let capacity = AVAudioFrameCount(Double(source.frameLength) * RATE / format.sampleRate) + 64
            guard let converted = AVAudioPCMBuffer(pcmFormat: target, frameCapacity: capacity) else { return }
            var given = false
            converter.convert(to: converted, error: nil) { _, status in
                status.pointee = given ? .noDataNow : .haveData
                defer { given = true }
                return given ? nil : source
            }
            if let samples = converted.floatChannelData?[0], converted.frameLength > 0 {
                deliver(Array(UnsafeBufferPointer(start: samples, count: Int(converted.frameLength))))
            }
        }
        try check(AudioDeviceCreateIOProcIDWithBlock(&proc, device, queue, block), "capture")
        try check(AudioDeviceStart(device, proc), "start")
    }

    func close() {
        if let proc {
            AudioDeviceStop(device, proc)
            AudioDeviceDestroyIOProcID(device, proc)
        }
        proc = nil
        if device != kAudioObjectUnknown { AudioHardwareDestroyAggregateDevice(device) }
        device = AudioObjectID(kAudioObjectUnknown)
        if tap != kAudioObjectUnknown { AudioHardwareDestroyProcessTap(tap) }
        tap = AudioObjectID(kAudioObjectUnknown)
    }
}

/// Core Audio is opened and closed on `audio`: it can block for as long as macOS waits for the
/// person's answer. Everything else runs on `queue`, which never waits for it.
final class Capture {
    private let queue: DispatchQueue
    private let audio = DispatchQueue(label: "cc.mento.system-audio.open")
    private var tap: Tap?      // on `audio`
    private var probe: Probe?  // on `audio`
    private var opening = false
    private var openAgain = false  // the output changed meanwhile
    private var isOpen = false
    private var pending: [Float] = []
    private var written = 0
    private let started = now()
    private var opened = 0.0      // last time the tap was opened, or tried
    private var delivered = 0.0   // last time it gave samples
    private var heard = false
    private var silent = false
    private var lastError = ""

    init(queue: DispatchQueue) { self.queue = queue }

    /// Opens the tap, again when the output changes: its format follows the output device.
    func open() {
        if opening {
            openAgain = true
            return
        }
        opening = true
        let probing = !heard
        audio.async { [self] in
            tap?.close()
            probe?.stop()
            tap = nil
            probe = nil
            var failure = ""
            do {
                tap = try Tap(queue: queue) { [weak self] in self?.receive($0) }
                if probing { probe = try Probe() }
            } catch {
                failure = (error as? Failure)?.text ?? error.localizedDescription
            }
            let done = tap != nil
            queue.async { [self] in finished(done, failure) }
        }
    }

    private func finished(_ done: Bool, _ failure: String) {
        opening = false
        isOpen = done
        opened = now()
        delivered = opened
        if !failure.isEmpty, failure != lastError { report("error", failure) }
        lastError = failure
        if heard { stopProbe() }  // heard before the probe was even kept
        if openAgain {
            openAgain = false
            open()
        }
    }

    private func stopProbe() {
        audio.async { [self] in
            probe?.stop()
            probe = nil
        }
    }

    private func receive(_ samples: [Float]) {
        delivered = now()
        pending += samples
        if !heard, samples.contains(where: { $0 != 0 }) {
            heard = true
            stopProbe()
            report("heard")
        }
    }

    /// Writes what the clock says is due.
    func tick() {
        let time = now()
        let due = Int((time - started) * RATE) - written
        var block = Array(pending.prefix(max(due, 0)))
        pending.removeFirst(block.count)
        let missing = due - block.count - Int(LATE * RATE)
        if missing > 0 { block += [Float](repeating: 0, count: missing) }
        if pending.count > Int(RATE) { pending.removeFirst(pending.count - Int(LATE * RATE)) }
        write(block)

        if !heard, !silent, time - started > SILENT_AFTER {
            silent = true
            report("silent")
        }
        // Not allowed yet, a device that stopped, or a step that failed
        if !opening, time - opened > RETRY, !heard || !isOpen || time - delivered > RETRY { open() }
    }

    private func write(_ block: [Float]) {
        var pcm = block.map { Int16(max(-1, min(1, $0)) * 32767).littleEndian }
        written += pcm.count
        pcm.withUnsafeMutableBytes { bytes in
            var offset = 0
            while offset < bytes.count {
                let n = Darwin.write(1, bytes.baseAddress! + offset, bytes.count - offset)
                if n < 0 && errno == EINTR { continue }
                if n <= 0 { exit(0) }  // the recorder is gone
                offset += n
            }
        }
    }
}

signal(SIGPIPE, SIG_IGN)
let queue = DispatchQueue(label: "cc.mento.system-audio")
let capture = Capture(queue: queue)
var output = AudioObjectPropertyAddress(
    mSelector: kAudioHardwarePropertyDefaultOutputDevice, mScope: kAudioObjectPropertyScopeGlobal,
    mElement: kAudioObjectPropertyElementMain)
AudioObjectAddPropertyListenerBlock(AudioObjectID(kAudioObjectSystemObject), &output, queue) { _, _ in
    capture.open()
}
let timer = DispatchSource.makeTimerSource(queue: queue)
timer.schedule(deadline: .now() + TICK, repeating: TICK)
timer.setEventHandler { capture.tick() }
queue.async { capture.open() }
timer.resume()
dispatchMain()
