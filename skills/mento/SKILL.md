---
name: mento
description: Enregistrements de réunions d'Alexis (CLI mento) — retrouver, lire, chercher dans les transcripts, suivre une réunion en direct (transcript live), lancer une transcription avec le contexte de la mission (vocabulaire, participants), renommer. À charger dès qu'il est question d'une réunion enregistrée, d'un transcript ou d'un compte rendu de réunion.
---

# mento

CLI (Linux, macOS, Windows) qui enregistre les réunions (micro à gauche, audio
système à droite) et les transcrit : sur le poste (moteur `local`, sans diarization,
ou WhisperX avec une carte NVIDIA) ou par Voxtral (API Mistral). Il s'arrête au transcript : les minutes, la
synthèse et le classement sont faits par la session Claude qui a le contexte de la
mission. Le stockage et le partage passent, en option, par le service en ligne mento.cc.

Un enregistrement se désigne par son id (nom du dossier), un préfixe ou un
morceau unique de ce nom, ou `last`. Toutes les commandes de lecture ont `--json` ;
`mento <commande> --help` donne l'usage détaillé et des exemples.

Si `mento` est introuvable, le CLI n'est pas installé : le dire, avec
`uv tool install git+https://github.com/otomata-tech/mento` puis
`mento install` (icône, plugin) et `mento setup` (jetons).

## Retrouver et lire

```bash
mento list [--since 7d|2026-11-01] [--limit N] [--json]
mento show <rec> [--json]       # durée, réglages de transcription, intervenants
mento cat <rec> [--speaker S] [--from 12:00] [--to 30:00]
mento search "texte" [--since 30d] [--speaker S] [-C 2]
mento path <rec>                # dossier : audio.mp3, transcript.txt, meta.json
```

`search` ignore la casse et les accents. Format d'une ligne de transcript :
`[mm:ss] INTERVENANT: texte` (`[h:mm:ss]` au-delà d'une heure). L'intervenant local
(Alexis) est fixé par la piste micro ; les autres sont `SPEAKER_00`, `SPEAKER_01`…, le nom
du participant quand il n'y en a qu'un (voir « Participants »), ou `Interlocuteurs` quand
les voix distantes ne sont pas distinguées (`OTHERS` dans les anciens transcripts).

## Transcrire

`stop` ne transcrit pas : c'est à toi de lancer la transcription, avec ce que
tu sais de la réunion (agenda, mission, invitation).

```bash
# vocabulaire de la mission ; participants : N, ou 2-4 si incertain
mento transcribe <rec> --prompt "Acme, URSSAF, DSN, Marie Dupont" --speakers 3 --language fr
```

- `--prompt` s'ajoute au contexte de l'enregistrement (ses `MENTO.md` figés et ce qui a été
  injecté, voir « Contexte ») ; 30 à 50 termes en tout
  (Whisper ne garde que ~220 tokens).
- `--speakers` est le réglage qui améliore le plus la diarization : compte tous
  les participants, Alexis compris. Seul WhisperX le prend.
- `--with "Camille Roux"` ajoute des participants à ceux de l'enregistrement (voir
  « Participants ») ; utile si personne ne les a déclarés pendant la réunion.
- Le moteur par défaut est `TRANSCRIBE_ENGINE` (`mento engine` l'affiche) ; non réglé :
  whisperx si l'outil WhisperX et une carte NVIDIA sont là, sinon `local`.
  `local` ne diarise pas : la piste micro donne `LOCAL_SPEAKER`, le reste est
  `Interlocuteurs` ou le nom du seul participant distant (tout `UNKNOWN` sans son distant) ;
  à toi d'attribuer les répliques d'après le contenu.
- `--engine voxtral` envoie l'audio à Mistral (`MISTRAL_API_KEY`) : à éviter pour
  une réunion confidentielle sans l'accord d'Alexis.
- Plusieurs minutes de GPU : lance-la en arrière-plan. Les réglages sont gardés
  dans `meta.json` (`show` les affiche) ; relancer écrase le transcript.

## Après la transcription

1. Lire le transcript (`cat`), attribuer les `SPEAKER_0x` (ou `Interlocuteurs`) à des
   personnes d'après le contenu et le contexte, corriger les mots mal entendus. La liste
   des participants de la réunion est dans `mento show <rec> --json`
   (`transcription.participants`, et `participants` pour ceux déclarés) : pars d'elle pour
   nommer chaque voix, et dis-le quand une attribution reste incertaine.
2. Rédiger minutes ou synthèse là où vit le projet (oto, Drive) — jamais dans
   le dossier de l'enregistrement, dont le transcript reste la source brute.
3. Donner un nom parlant : `mento rename <rec> point_client_onboarding`
   (`[a-z0-9_]`, 50 caractères, le préfixe de date est conservé). Un enregistrement lancé
   avec des participants porte déjà leurs noms (`20261215_camille_roux`) : renomme-le
   d'après le sujet si c'est plus parlant.
4. Si Alexis veut partager ou garder la réunion en ligne : `mento push <rec>`
   (`--with-audio` pour le mp3) l'envoie sur mento.cc. Le push est idempotent :
   le relancer met à jour. La synthèse et le lien de partage passent ensuite par le
   serveur MCP `mento` que déclare ce plugin (connexion par le compte d'Alexis au
   premier usage, `/mcp`) : il sert aussi à retrouver une réunion déjà en ligne.

## Enregistrer

```bash
mento start [--live | --no-live] [--with "Camille Roux"] | pause | resume | stop [--trim] | status [--json]
```

## Participants

À côté du vocabulaire, la liste des participants de la réunion :
- déclarés : `mento start --with "Camille Roux"` (à répéter, ou noms séparés par des
  virgules), `mento live --with …` pendant la réunion (remplace la liste), ou le champ
  Participants de la page sur mento.cc ; gardés dans `meta.json` ;
- puis les noms qui suivent `Participants :` (jusqu'à la fin de la ligne) dans le contexte
  (`MENTO.md`, `mento context "Acme, DSN. Participants : Camille Roux"`, `--prompt`).

Alexis (`LOCAL_SPEAKER`) peut y figurer, il est écarté. Leurs noms servent aussi de vocabulaire.
- **Un seul participant distant** : le côté distant porte son nom, en direct et dans le
  transcript final — sauf si la diarisation trouve plusieurs voix distantes (on ne devine
  pas : `SPEAKER_xx` restent).
- **Plusieurs** : le direct dit `Interlocuteurs`, le transcript final garde `SPEAKER_xx` ;
  la liste est écrite dans `meta.json` (`transcription.participants`, envoyée par `mento push`)
  et c'est à toi d'attribuer chaque `SPEAKER_xx` à un nom.
- Démarré sans nom mais avec des participants, l'enregistrement est nommé d'après eux.

## Contexte d'une réunion

Les mots que la transcription doit connaître (noms, produits, sigles), en trois couches :
1. `MENTO.md` global (`~/.config/mento/MENTO.md`) : le vocabulaire de toujours ;
2. `MENTO.md` local : celui du dossier d'où `mento start` est lancé (le dossier d'une
   mission). Les deux sont figés dans l'enregistrement au démarrage ;
3. l'injection pendant la réunion : `mento context "…"` (ou `--prompt` au lancement), ou le
   champ contexte de la page de l'enregistrement sur mento.cc, qui écrit au même endroit.

Termes séparés par des virgules ou des retours à la ligne ; titres `#`, puces et
`<!-- commentaires -->` ignorés. Le live le relit avant chaque morceau, la transcription
finale s'en sert aussi. Pour une mission suivie souvent, propose à Alexis un `MENTO.md` dans
son dossier plutôt que de réinjecter à chaque réunion.

## Suivre une réunion en direct

Le live démarre avec chaque enregistrement (`LIVE=1`, la valeur par défaut ; `--no-live`
pour s'en passer). S'il ne peut pas tourner, l'enregistrement part quand même et le dit.

```bash
mento live                                     # affiche live.txt (le lance s'il ne tourne pas)
mento context "Acme, URSSAF, DSN, Marie Dupont"   # injecte le contexte de la réunion en cours
mento context                                  # affiche le vocabulaire et les participants en vigueur
```

**Injecte le contexte dès que tu sais de quelle réunion il s'agit**, s'il manque aux
`MENTO.md` : sujet, vocabulaire de la mission (30 termes au plus), et les participants
— `mento live --with "Camille Roux"`, ou `Participants : …` en fin de
`mento context` —, ce qui met leur nom sur les répliques quand il n'y en a qu'un.
`mento context` remplace l'injection précédente (pas d'ajout). Avec
`LIVE_PUSH=1`, le live part aussi sur la page de l'enregistrement sur mento.cc, où Alexis
peut lire le direct et changer le contexte et les participants.

`live.txt` (dans `mento path`) grossit toutes les ~3 à 6 s avec whisperx (modèle
`LIVE_MODEL`, large-v3-turbo par défaut ; ~10 à 20 s avec `local` et voxtral) :
`[mm:ss] Alexis: …` / `[mm:ss] Camille Roux: …` avec un seul participant distant,
`[mm:ss] Interlocuteurs: …` sinon (`UNKNOWN` tant qu'aucun son distant n'est passé ou en
présentiel). Plusieurs interlocuteurs distants ne sont pas distingués en direct.
Pour recevoir le flux en direct, lance `mento live -f` sous l'outil Monitor (ou
en arrière-plan) : chaque ligne arrive comme un événement pendant que tu continues, et
la commande s'arrête seule au stop. Jamais au premier plan : elle bloque jusqu'à la fin
de la réunion. Pour un coup d'œil ponctuel : `mento live` (sans `-f`). Le moteur est celui
de `TRANSCRIBE_ENGINE` : `local` et whisperx tournent sur le poste (modèle chargé une fois) ; avec
`--engine voxtral`, l'audio va chez Mistral, même réserve de confidentialité qu'en
transcription. Après `stop`, la transcription
diarisée se lance comme d'habitude ; `live.txt` n'en tient pas lieu.

Alexis le pilote d'ordinaire par l'icône du panneau (`mento tray`).
N'arrête jamais un enregistrement en cours sans qu'il le demande.
