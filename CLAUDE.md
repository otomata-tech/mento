# mento

CLI Python (Linux, macOS, Windows) pour enregistrer des réunions et les transcrire.
S'arrête au transcript : minutes et synthèse sont faites par la session Claude qui a le
contexte. Le dépôt est aussi un plugin Claude Code (et sa propre marketplace) qui livre
la skill `skills/mento/`. Le CLI s'appelle comme le service en ligne mento.cc (stockage et
partage, serveur dans `otomata-tech/mento.cc`), où `mento push` envoie les enregistrements
et d'où `mento pull` reprend, pour les transcrire ici, ceux faits dans le navigateur.
Config : `~/.config/mento/config`.

## Installation et dev

```bash
uv tool install -e .     # installation de dev : la commande suit le checkout
mento install   # icône au démarrage, entrée de menu, plugin dans chaque ~/.claude*/
mento login     # compte mento.cc par le navigateur, et ses réglages
mento setup     # LOCAL_SPEAKER, jetons (HF, Mistral), moteur…
uv run pytest -q         # la CI couvre les 3 OS
```

WhisperX est un outil à part (`uv tool install whisperx --python 3.12`), appelé en
commande : il amène PyTorch et impose sa version de Python.

## Architecture (`src/mento/`)

- `recorder.py` : processus d'enregistrement détaché (`control.spawn_recorder`). Un thread
  par périphérique (soundcard) écrit `mic.pcm` / `system.pcm` (s16le 48 kHz mono) dans le
  dossier ; pause = périphériques fermés + pistes réalignées ; stop = encodage en
  `audio.mp3` stéréo (micro à gauche, système à droite, tag `DUAL_TRACK_TAG`).
- `session.py` : `state.json` écrit par le seul recorder, avec heartbeat ; ordres par le
  fichier `control`. Heartbeat périmé = `interrupted`, et `stop` encode ce qui a été capté.
  Dossier d'état privé (`platformdirs.user_runtime_dir`).
- `devices.py` : micro par défaut + loopback du haut-parleur par défaut (moniteur
  Pulse/PipeWire, WASAPI) ; macOS : BlackHole / Background Music s'il y en a un, sinon
  `mac_audio.py`, sinon micro seul.
- `mac_audio.py` : son du système sur macOS ≥ 14.2, par `mento-system-audio`
  (`packaging/macos/system_audio.swift`, compilé par `mento.spec`, livré dans Mento.app) : s16le
  48 kHz mono sur stdout au rythme de l'horloge, événements JSON sur stderr. Apple ne documente
  ni l'état de l'autorisation ni l'effet d'un refus : le programme joue un son à -80 dBFS que
  sa propre capture doit entendre, sinon `problem` devient l'avertissement de la session. Il
  rouvre la capture quand la sortie change ; mort, il est relancé, le micro continue.
- `transcribe.py` : moteur `local` (`local_whisper.py`, dans le processus : mlx-whisper sur
  Mac Apple Silicon, faster-whisper CPU int8 ailleurs, `LOCAL_MODEL` large-v3-turbo, pas de
  diarization), WhisperX (commande) ou Voxtral (API Mistral, `diarize`, `context_bias` en mots isolés ; modèles admis : `config.VOXTRAL_MODELS`) →
  segments → `transcript.label` fixe `LOCAL_SPEAKER` d'après la piste micro, `REMOTE`
  (« Interlocuteurs ») pour les segments non diarisés ; `name_remote` met le nom du seul
  participant distant quand la diarisation ne trouve qu'une voix distante. `resolve_engine` : `TRANSCRIBE_ENGINE`, sinon whisperx si
  l'outil et `nvidia-smi` sont là, sinon local. `mento engine` / menu de l'icône
  (« Transcription ») écrivent `TRANSCRIBE_ENGINE` par `config.store`.
- `live.py` : transcription live, processus détaché (`control.start_live`) qui suit
  `mic.pcm`/`system.pcm`, coupe au point le plus calme (whisperx 3-6 s, local et voxtral
  10-20 s, `PIECES`) → `live.txt` ; lancé avec chaque enregistrement (`LIVE=1`). Contexte relu à
  chaque morceau (`context.py`) : `MENTO.md` global et local figés au démarrage, puis
  l'injection (`context.txt` : `mento context`, `--prompt`, page mento.cc), et les participants
  (`context.participants` : déclarés dans `meta.json` par `--with` ou la page, puis lignes
  `Participants : …`) ; local et whisperx
  reçoivent aussi la fin du texte déjà transcrit, sauf celle d'un morceau qui a bouclé.
  Boucles de Whisper (même suite de mots ≥ 3 fois, ≥ 8 mots) coupées à une occurrence par
  `transcript.clean`, au live comme au transcript final (tous moteurs).
  `LIVE_PUSH=1` : `live_push.Sender`, dans son propre fil, envoie les lignes de `live.txt` que mento.cc n'a pas (`push.LivePush`,
  `POST /recordings/{id}/live`, idempotent par seq) et rapporte le contexte et les participants de la page (`participants`
  absent = serveur plus ancien, pas de synchro). Dans la boucle, un serveur muet (30 s d'attente par appel) laissait
  transcrire 9 s de réunion par minute (mesuré le 21/12/2026) : rien de réseau ne doit y revenir. Au stop, `transcript.txt`
  n'attend l'envoi que `LAST_SEND_S`.
  Couper aux pauses plutôt qu'à 6 s (whisperx) : essayé le 22/12/2026 sur trois réunions (5 min chacune), écarté. 0,5 à 0,8 s
  de gagnées, mais des morceaux plus courts, et plus de mots faux dans deux réunions sur trois (+2 et +4 points).
  Moteur local : `InProcessWhisper`, modèle chargé au démarrage dans le fil de la boucle.
  Moteur whisperx : `whisper_worker.py` tourne sous le Python de l'outil WhisperX
  (`transcribe.whisperx_python`) et garde faster-whisper chargé (il importe
  `local_whisper.py` depuis son dossier) ; voxtral : l'API. Sortie : `LOCAL_SPEAKER` / côté distant via `transcript.classify` sur tout
  l'historique des niveaux, le côté distant au nom du seul participant distant, sinon
  `Interlocuteurs` ; progression et heartbeat dans `live.json`. Ouvre et ferme
  les pistes à chaque lecture (le recorder les supprime au stop).
  **Le direct est le transcript de référence** (décision du 15/12/2026) : au stop, le
  processus passe en `finishing`, attend `audio.mp3` (pistes supprimées), transcrit le
  reste depuis le mp3 (`decode_tail`, 3 essais par morceau), écrit `live.txt` en
  `transcript.txt` (côté distant renommé d'après les participants connus à la fin ; un
  transcript déjà là est gardé), `meta.json` `transcription.source: "live"`, puis avec
  `AUTO_PUSH` l'envoie avec `audio.mp3` (`LivePush.push_transcript` = `push.push`, sous un fil qui
  entretient le heartbeat : 64 Mo pour 40 min dépassent `HEARTBEAT_TIMEOUT` sur une ligne lente) ; `done`
  porte `transcript` (`written`/`kept`) et `sent` ou `send_error`. `mento stop` attend
  (`live.wait_finished`, `FINISH_TIMEOUT` 10 min, heartbeat) et le rapporte ; échec d'envoi
  = code 1, transcript local gardé, repris par l'icône (`outbox.py`). `mento refine` (alias de
  `transcribe`, `source: "audio"`) remplace par la transcription complète diarisée et
  l'envoie avec `AUTO_PUSH`.
- `library.py` : list/show/cat/search/rename, `meta.json`. `push.py` : API mento (le titre
  d'un dossier venu du web est celui de `meta.json`). L'audio part par défaut (décision d'Alexis
  du 22/12/2026, 3.13.0) : `mento push`, la fin du direct et `mento refine` l'envoient, `--no-audio`
  l'écarte ; un mp3 déjà sur mento.cc (même SHA-256) n'est pas renvoyé.
  Identité (3.18.0) : `mento_ref` et `mento_id` dans `meta.json`, posés au premier envoi ; le ref est le nom qu'avait
  alors le dossier (`PUT /recordings/by-ref/{ref}`), un renommage ne crée plus de doublon. Envois plus anciens :
  retrouvés par l'id (`live.json`, réunions du web) ou l'heure de début (`known_ref`).
- `outbox.py` (3.18.0, demande d'Alexis du 22/12/2026) : réunion finie marquée `to_send` dans son `meta.json` avant l'envoi,
  démarquée après ; reprise par l'icône (`mento push --pending`, 5 min, jamais pendant un enregistrement). Seul ce
  que mento devait envoyer de lui-même est marqué : les anciennes réunions ne partent jamais seules (parole de tiers).
  `AUTO_PUSH` (réunion finie) est séparé de `LIVE_PUSH` (lignes en direct). Jamais activé en silence (3.19.0) : la
  question est posée par `mento login` et `setup` (`AUTO_PUSH_QUESTION`) ou, sur un poste déjà connecté, par une
  notification de l'icône ; `ask` = poste
  neuf sans réponse, rien ne part ; vide = poste connecté avant la question, comme `LIVE_PUSH` jusqu'à sa réponse. Propre à chaque poste,
  pas gardé sur le compte. Une réunion supprimée sur mento.cc n'y revient pas d'elle-même (`push(by_itself=True)`),
  seul `mento push` l'y remet. Se change dans l'icône (« Finished meetings ») ou par `mento auto-push on|off`.
- `pull.py` (`mento pull`, 3.9.0) : réunions enregistrées depuis le navigateur avec « Sur mon
  poste » (mento.cc, `capture.transcribe_with=poste`). `GET /captures?transcribe_with=poste&
  status=queued`, puis pour chacune dont l'audio est prêt : réservation `POST
  /recordings/{id}/capture/claims` (409 = prise ailleurs, sautée), renouvelée par `Renewal`
  (thread, `PUT …/claims/{claim}` toutes les 5 min ; échue côté serveur au bout de 15 min),
  MP3 assemblé par le serveur téléchargé par URL signée (SHA-256 vérifié) dans le dossier
  `<external_ref>` (`meta.json` : `source: "web"`, `mento_id`, `title`, `started_at`,
  `duration_s`, participants déclarés ; contexte de la page → `context.txt`, `MENTO.md` figés),
  `transcribe.transcribe` (moteur configuré), dépôt `PUT …/claims/{claim}/transcript`. Échec de
  transcription → `POST …/failure` (visible sur la page) ; téléchargement raté ou Ctrl-C →
  `DELETE` (remise en file) ; dépôt raté → transcript gardé, renvoyé au prochain `pull` sans
  refaire la transcription. Refusé pendant un enregistrement. La PR du CLI suppose l'API de la
  PR « transcription sur le poste » de mento.cc.
- `account.py` (`mento login`, 3.14.0, demande d'Alexis du 22/12/2026 : un compte, plusieurs postes) : connexion
  calquée sur RFC 8628 (`POST /device-links`, page `mento.cc/poste`, relevé `/device-links/token`, refus par le
  `code` du problem+json → `PushError.code`), jeton dans `MENTO_API_TOKEN` ; puis `Account.sync` compare les
  réglages du poste (`config.ACCOUNT_KEYS` : ceux qui décrivent la personne, et le `MENTO.md` global) à ceux du
  compte (`/me/poste-config`) : ce qui manque d'un côté vient de l'autre, une différence se demande (`--force` :
  le compte gagne ; sans terminal : rien n'est écrasé). Ce qui dépend du poste (dossier, moteur, modèles, GPU)
  n'y va jamais, et seules ces clés sont relues : un compte ne peut pas changer `MENTO_API_URL`. Le
  PUT remplace tout : `keep` renvoie ce qu'il ne connaît pas. `mento setup` y met ce qui vient d'être saisi. Déjà
  connecté : `mento login` ne fait que comparer, `--poste NOM` refait la connexion. Clés tierces (3.15.0,
  `config.ACCOUNT_SECRETS`, `/me/poste-secrets`, chiffrées par mento.cc) : `sync_secrets`, même comparaison, mais
  une clé ne part sur le compte que sur un oui (`login` comme `setup`), jamais avec `--force` ni sans terminal,
  et ne s'affiche que masquée ; 503 = ce serveur n'en garde pas (`NoSecrets`), dit sans faire échouer la connexion.
- `dictate.py` (`mento dictate`, 3.10.0, demande d'Alexis du 18/12/2026 pour la dictée F8 dans kitty) : un WAV
  court (16 kHz mono s16) → texte sur stdout, sans saut de ligne hors terminal. Moteurs locaux seuls (voxtral
  refusé). Un serveur détaché (`python -m mento.dictate`, journal `dictate.log` dans le dossier d'état) garde le
  modèle chargé : 8 s de chargement sur le GPU, puis ~1 s par appel CLI compris ; le premier appel le lance,
  `--warm` le lance d'avance, `--stop` l'arrête, 30 min sans requête l'arrêtent. `multiprocessing.connection`
  (socket du dossier d'état privé, tube nommé sous Windows) avec une clé dans ce dossier ; un seul serveur par
  `flock` (`dictate.lock`). Vocabulaire : MENTO.md global et du dossier courant, puis `--prompt`.
  `--listening PID|off` (3.11.0, demande d'Alexis du 21/12/2026) : l'outil de dictée dit qu'il enregistre, PID
  étant son enregistreur (`dictate-listening.pid` du dossier d'état) ; `status --json` porte `dictating: true`
  tant que ce processus vit (un fichier laissé par un enregistreur mort est ignoré), et l'icône l'affiche
  par un micro (« Dictating »), sans relever les réunions web pendant ce temps (GPU). Le script de
  dictée F8 de kitty l'appelle au début et à la fin de chaque enregistrement.
- `dictate_type.py` + `keyboard.py` (`mento dictate --type`, 3.17.0, demande du 22/12/2026) : la dictée complète dans
  le champ actif, Linux seul. Un appel lance un processus détaché, le suivant l'arrête (SIGINT au pid du verrou
  `dictate-type.lock`). `recorder.Track` à 16 kHz, tout le son retranscrit à chaque passage, texte corrigé par retours
  arrière. ydotool ne fait que presser des touches (son `type` suppose un clavier US) : disposition lue par
  libxkbcommon, touches mortes comprises ; un caractère sans touche est refusé avant toute frappe. Erreurs en
  notification : un raccourci n'a pas de terminal. Le texte dicté ne va jamais dans un journal.
- `tray.py` : Linux → `tray_appindicator.py` sous le Python système (PyGObject) ;
  Windows/macOS → pystray. Les deux passent par `tray_core.py` et le CLI. « Refine
  transcript » (`mento refine last`, à l'arrêt) tourne à part des autres actions, avec une
  notification à la fin. Relevé des réunions web : `mento pull --auto` toutes les 5 min
  (`PULL_EVERY`, première fois 1 min après le lancement), seulement à l'arrêt et hors
  affinage, dans un thread ; `--auto` ne dit rien sans `MENTO_API_TOKEN`, pendant un
  enregistrement ou sans rien à faire, d'où une notification seulement quand une réunion a
  été transcrite ou a échoué. Pas d'entrée de menu : `mento pull` à la main au besoin.
- `remote.py` (3.16.0, demande d'Alexis du 20/12/2026) : enregistrement demandé depuis une session Claude (MCP
  `remote_start`, `/start-requests`, échéance 2 min). Relevé toutes les 20 s par un fil de `mento status --watch`,
  que l'icône garde déjà ouvert (pas un programme lancé toutes les 20 s) : la ligne d'état porte
  `start_requested`, l'icône lance `mento start --requested ID` (réserve, démarre, rapporte le dossier ou l'erreur)
  et notifie toujours : aucun enregistrement ne part sans icône ni notification. Sans icône, la demande échoit.
- `install.py` : intégration bureau par OS, plugin Claude par compte (`CLAUDE_CONFIG_DIR`).
- `packaging/` : builds Windows et macOS par PyInstaller (`mento.spec`, un dossier, deux
  programmes : `mento` console et `mento-tray` sans console ; `Mento.app` sur Mac) et Inno
  Setup (`windows/mento.iss`) ; workflow `build.yml` (artefacts de l'exécution ; sur une
  étiquette `vX.Y.Z`, release GitHub avec les deux installateurs, `SHA256SUMS` et des notes
  générées ; sinon essai à blanc de la release). Gelé, `sys.executable` est `mento` : `entry_cli.py` reçoit les
  `-m mento.recorder` / `-m mento.live` de `control.spawn_detached`.
- `icons/` : logo simplifié choisi par Alexis le 22/12/2026 (deux barres, deux lignes), copies des fichiers du studio ; états de
  la barre (choix d'Alexis du 22/12/2026 : gris au repos, blanc sur pastille rouge en réunion, orange en pause,
  rouge et « ! » interrompu, micro bleu en dictée ; lisibles sur barre claire et sombre) en SVG (AppIndicator, par nom), PNG et `@2x.png` (pystray) ; `mento.svg` (entrée
  de menu Linux), `mento.ico` (raccourcis Windows, exe, installateur) ;
  `packaging/macos/mento.icns` (Mento.app) et `.claude-plugin/icon.png`, rendus depuis `mento.svg`, marges des précédents.

## Pièges

- `local_whisper.py` n'importe aucun module mento (chargé aussi par `whisper_worker.py`
  sous un autre Python). Vocabulaire : `hotwords` de faster-whisper (remis dans l'amorce de
  chaque fenêtre de 30 s, terminé par un point sinon le texte suivant perd sa ponctuation),
  fin du texte en `initial_prompt` ; mlx-whisper n'a pas de hotwords, tout va dans
  l'amorce. `condition_on_previous_text` coupé (moteur de boucles), `no_repeat_ngram_size`
  à 10 (faster-whisper seul ; `repetition_penalty` testé, perd des mots). mlx-whisper déclare
  torch en dépendance sans l'importer pour transcrire. Ses streams MLX sont liés au fil qui les crée : charger et transcrire dans
  le même fil.
- `whisper_worker.py` : le WAV est lu à la main (le décodeur PyAV de faster-whisper casse
  sur la version que WhisperX épingle) et `import torch` précède faster-whisper sur cuda
  (CTranslate2 ne trouve pas seul le cuBLAS des roues nvidia-*).
- Icône : rien de lourd à chaque seconde. L'état vient d'un seul processus gardé ouvert, `mento status --json
  --watch` (une ligne par seconde, avec le moteur ; `tray_core.Model.follow`, relancé au plus toutes les
  `WATCH_RETRY` s s'il s'arrête) ; `mento list` n'est relu qu'au changement d'état, après une action ou toutes
  les `RECENT_TTL` s ; l'AppIndicator ne pousse au panneau que ce qui a changé (chaque `set_*` est un message
  D-Bus). Avant le 19/12/2026, un `mento status` par seconde chargeait numpy et ses fils de calcul : 11 % d'un
  cœur et un portable à 91 °C. numpy n'est donc importé que dans les fonctions qui traitent l'audio (`live`,
  `local_whisper`, `control.stop`), test `test_the_cli_loads_without_numpy`. Un rappel passé à `GLib.idle_add`
  doit rendre False (`once`), sinon GLib le relance en boucle.
- Fichiers d'état (`state.json`, `live.json`, `control`) : écrits et lus par `atomic.py` seulement. Sous Windows, un
  fichier ouvert ailleurs ne se remplace pas (`PermissionError`) : l'icône lisait, l'enregistreur s'arrêtait en
  « failed » ; réessayé 2 s au plus (`test_session.py`, qui échoue sans cela sous Windows).
- soundcard perd un tiers des trames sans `blocksize` explicite au `recorder()`.
- soundcard (Pulse) nomme son client d'après `sys.argv[1]` et plante sans ; et il lui
  faut le vrai `XDG_RUNTIME_DIR` (ne pas le surcharger en test).
- Pas de ffprobe dans imageio-ffmpeg : durée et tag se lisent dans la bannière de
  `ffmpeg -i` (`media.probe`).
- Deux pistes : chaque canal est normalisé à part avant le downmix (le moniteur suit le
  volume de sortie), puis `transcript.py` attribue à `LOCAL_SPEAKER` les segments où le
  micro est actif (trames de 100 ms, au-dessus du bruit de fond et de la fuite des
  haut-parleurs). Sans audio distant (présentiel), diarization seule.
- Transcripts : `[mm:ss]`, `[h:mm:ss]` au-delà d'une heure ; les anciens laissaient les
  minutes dépasser 59, `library.LINE_RE` lit les deux. L'orateur peut contenir des espaces
  (nom d'un participant) ; les anciens disaient `OTHERS` là où les nouveaux disent
  `Interlocuteurs` : simple étiquette, lue comme une autre.
- Plugin : Claude Code le met en cache **par version** ; toute modification de la skill
  exige d'incrémenter `version` dans `.claude-plugin/plugin.json` (et `pyproject.toml`).
  Valider avec `claude plugin validate .`.
- Connexion au MCP de mento.cc : le plugin ne déclare pas de MCP (décision du 21/12/2026) ;
  le MCP de mento.cc est un connecteur claude.ai (connecteur personnalisé `https://mento.cc/mcp`,
  découverte d'auth.mento.cc par les métadonnées de ressource protégée et CIMD, sans ID client),
  que Claude Code reçoit de claude.ai ; un plugin antérieur à 3.12.0 le déclarait
  (`plugin:mento:mento`), et un profil Claude Code peut en garder l'ancien client OAuth dans
  `.credentials.json`.
- `push` et `pull` suivent le contrat de l'API mento (`/api/v1`, Bearer `MENTO_API_TOKEN`,
  erreurs RFC 9457, `PushError.status`) : PUT by-ref idempotent, transcript en text/plain,
  audio par URL S3 signée dans les deux sens (Cloudflare plafonne les corps à 100 Mo).
  L'en-tête et les minutes sont écrits par l'agent par le connecteur MCP de mento.cc (ajouté
  sur claude.ai ou via `claude mcp add`), que Claude Code reçoit de son compte ; la synthèse
  va dans la documentation du projet.
- Release : l'étiquette `vX.Y.Z` doit être la version de `pyproject.toml` (sinon le build
  échoue) ; elle se pose sur master après fusion : `git tag vX.Y.Z <sha> && git push origin
  vX.Y.Z`. Installateurs non signés (pas de Developer ID Apple ni de certificat Windows).
