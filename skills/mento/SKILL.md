---
name: mento
description: Enregistrements de réunions de l'utilisateur (CLI mento), pour lancer une réunion avec le contexte de la mission (vocabulaire, participants), la suivre en direct, retrouver, lire, chercher dans les transcripts, affiner une transcription (séparation des voix), renommer, transcrire sur le poste les réunions enregistrées depuis le navigateur (mento pull). À charger dès qu'il est question d'une réunion enregistrée, d'un transcript ou d'un compte rendu de réunion.
---

# mento

CLI (Linux, macOS, Windows) qui enregistre les réunions (micro à gauche, audio
système à droite) et les transcrit en direct pendant la réunion : sur le poste (moteur
`local`, ou WhisperX avec une carte NVIDIA) ou par Voxtral (API Mistral). Le transcript du
direct devient celui de la réunion à l'arrêt. Il s'arrête au transcript : les minutes, la
synthèse et le classement sont faits par la session Claude qui a le contexte de la
mission. Le stockage et le partage passent, en option, par le service en ligne mento.cc.

Un enregistrement se désigne par son id (nom du dossier), un préfixe ou un
morceau unique de ce nom, ou `last`. Toutes les commandes de lecture ont `--json` ;
`mento <commande> --help` donne l'usage détaillé et des exemples.

Si `mento` est introuvable, le CLI n'est pas installé : le dire, avec
`uv tool install git+https://github.com/otomata-tech/mento` puis
`mento install` (icône, plugin), `mento login` (compte mento.cc : l'utilisateur accepte le poste
dans son navigateur, et ses réglages le suivent) et `mento setup` (nom, moteur, autres jetons).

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
(l'utilisateur, `LOCAL_SPEAKER`) est fixé par la piste micro ; les autres sont `SPEAKER_00`, `SPEAKER_01`…, le nom
du participant quand il n'y en a qu'un (voir « Participants »), ou `Interlocuteurs` quand
les voix distantes ne sont pas distinguées (`OTHERS` dans les anciens transcripts).

## Le transcript d'une réunion

**Le transcript du direct est la référence.** À `mento stop` (ou Stop dans l'icône), le
direct transcrit ce qui lui restait, puis `live.txt` devient `transcript.txt` (même format)
et `meta.json` le dit (`transcription.source` = `live`, moteur, modèle, participants). Avec
`AUTO_PUSH=1`, la réunion finie part aussitôt sur mento.cc, transcript et audio, sans autre
geste. C'est un choix de l'utilisateur, demandé à `mento login` (`mento auto-push on|off`) : ne le
change pas à sa place. Si l'envoi échoue, `stop` le dit et l'icône le reprend seule toutes les 5 min ;
`mento status` montre ce qui attend, `mento push --pending` l'envoie tout de suite.
L'attente est bornée (10 min) : si le direct a échoué ou n'a pas fini, `stop` le dit et
il faut lancer `mento refine`. Sans direct (`--no-live`), `stop` ne transcrit pas.

Le direct distingue l'utilisateur (piste micro) du côté distant, mais pas les voix distantes
entre elles : `Interlocuteurs`, ou le nom du seul participant distant.

### Affiner

`mento refine` (alias de `mento transcribe`) refait la transcription complète de l'audio,
avec séparation des voix, et remplace le transcript du direct (`source` = `audio`) ; avec
`AUTO_PUSH`, il l'envoie aussi sur mento.cc. L'utilisateur peut le lancer depuis l'icône
(« Refine transcript », sur le dernier enregistrement). **Lance-le quand l'attribution
des répliques compte** : compte rendu à plusieurs voix distantes, citations, décisions
à attribuer. Pour un point à deux ou une synthèse du fond, le direct suffit.

```bash
# vocabulaire de la mission ; participants : N, ou 2-4 si incertain
mento refine <rec> --prompt "Acme, URSSAF, DSN, Marie Dupont" --speakers 3 --language fr
```

- `--prompt` s'ajoute au contexte de l'enregistrement (ses `MENTO.md` figés et ce qui a été
  injecté, voir « Contexte ») ; 30 à 50 termes en tout
  (Whisper ne garde que ~220 tokens).
- `--speakers` est le réglage qui améliore le plus la diarization : compte tous
  les participants, l'utilisateur compris. Seul WhisperX le prend.
- `--with "Camille Roux"` ajoute des participants à ceux de l'enregistrement (voir
  « Participants ») ; utile si personne ne les a déclarés pendant la réunion.
- Le moteur par défaut est `TRANSCRIBE_ENGINE` (`mento engine` l'affiche) ; non réglé :
  whisperx si l'outil WhisperX et une carte NVIDIA sont là, sinon `local`.
  `local` ne diarise pas : affiner avec lui ne sépare pas les voix distantes (la piste
  micro donne `LOCAL_SPEAKER`, le reste est `Interlocuteurs` ou le nom du seul participant
  distant, tout `UNKNOWN` sans son distant) ; pour séparer les voix, whisperx ou voxtral.
- `--engine voxtral` envoie l'audio à Mistral (`MISTRAL_API_KEY`) : à éviter pour
  une réunion confidentielle sans l'accord de l'utilisateur.
- Plusieurs minutes de GPU : lance-la en arrière-plan. Les réglages sont gardés
  dans `meta.json` (`show` les affiche) ; relancer écrase le transcript.

## Après la réunion

1. Lire le transcript (`cat`), attribuer les `SPEAKER_0x` (ou `Interlocuteurs`) à des
   personnes d'après le contenu et le contexte, corriger les mots mal entendus. La liste
   des participants de la réunion est dans `mento show <rec> --json`
   (`transcription.participants`, et `participants` pour ceux déclarés) : pars d'elle pour
   nommer chaque voix, et dis-le quand une attribution reste incertaine.
2. Donner un nom parlant : `mento rename <rec> point_client_onboarding`
   (`[a-z0-9_]`, 50 caractères, le préfixe de date est conservé). Un enregistrement lancé
   avec des participants porte déjà leurs noms (`20261215_camille_roux`) : renomme-le
   d'après le sujet si c'est plus parlant.
3. Si l'utilisateur garde ses réunions sur mento.cc, l'y mettre si elle n'y est pas : avec
   `AUTO_PUSH`, elle y est déjà (à l'arrêt comme après un affinage) ; sinon
   `mento push <rec>` (avec le mp3, sauf `--no-audio`), idempotent : le relancer met à jour la même réunion,
   même si le dossier a été renommé depuis.
   Une réunion enregistrée depuis le navigateur y est déjà.
4. **Finaliser la fiche sur mento.cc**, par le connecteur MCP de mento.cc (outils `recording`,
   `headline`, `minutes`, `share`…), que l'utilisateur ajoute sur claude.ai (Paramètres →
   Connecteurs → Ajouter un connecteur personnalisé, URL `https://mento.cc/mcp`, connexion par
   le compte mento.cc). S'il n'est pas là, le dire à l'utilisateur et lui donner cette marche
   à suivre, sans contournement. mento.cc n'écrit rien lui-même : c'est toi qui as le contexte
   du projet.
   - **En-tête** : `headline` op=write, `title` = un titre court et parlant (le sujet, pas
     la date ni le nom du dossier ; il s'affiche à la place du titre technique), `summary`
     = quelques lignes tirées du contexte du projet (l'enjeu, ce qui a été décidé, la
     suite). Une réunion avec en-tête est « finalisée ».
   - **Minutes** : `minutes` op=write (nom `minutes`), en markdown : qui a dit quoi, les
     décisions, les actions (qui, quoi, pour quand). Elles sont attachées à la réunion et
     faites pour être partagées avec ses participants : rien de ce qui ne regarde que
     l'utilisateur (stratégie, jugements, contexte interne du projet).
   - La réunion se retrouve par `recording` op=search (titre, mots du transcript) ou
     op=list ; une réunion venue du navigateur porte son id dans `meta.json` (`mento_id`).
5. **La synthèse** (ce que la réunion change pour le projet) va là où vit le projet
   (documentation du projet, Drive, dépôt) : jamais sur mento.cc, jamais dans le dossier
   de l'enregistrement, dont le transcript reste la source brute.
6. Partager ou envoyer, seulement sur demande de l'utilisateur : `share` op=create (par
   défaut les minutes seules, 30 jours ; le transcript et l'audio seulement sur demande
   expresse) ; `export_url` (document `minutes:minutes` ou `transcript`, format `pdf` ou
   `md`) rend une URL de 15 minutes d'un PDF mis en page (logo, en-tête, date, durée,
   participants) à télécharger aussitôt pour le joindre à un e-mail.

### Finaliser les anciennes réunions

À la demande de l'utilisateur, `recording` op=list `has=["transcript"]` `lacks=["headline"]`
liste les réunions à finaliser (filtre « À finaliser » de la page). Pour chacune :
retrouver le projet dont elle relève (titre, participants), lire le transcript
(`transcript`, par tranches pour une longue réunion), puis poser l'en-tête et les minutes
comme ci-dessus. Les minutes nommées `synthese` (ancien nom des minutes sur mento.cc) sont
des minutes : les garder telles quelles, la réunion n'a alors besoin que de son en-tête.
Demande à l'utilisateur avant d'en traiter beaucoup d'un coup.

## Réunions enregistrées depuis le navigateur

Une réunion enregistrée sur `me.mento.cc/enregistrer` (téléphone posé sur la table) avec
« Sur mon poste » attend sur mento.cc que le CLI de l'utilisateur la transcrive (« En attente de
ton poste » sur sa page). `mento pull` les prend une à une : réservée pour ce poste, audio
téléchargé dans un dossier de la bibliothèque au nom de l'enregistrement
(`20261215_143205_web-a1b2c3`, `meta.json` : `source` = `web`, `mento_id`, titre,
participants saisis sur la page ; le contexte saisi devient le contexte injecté), transcrite
par le moteur configuré, transcript renvoyé sur la page. Un échec s'affiche sur la page, où
l'utilisateur peut la confier à Mistral. L'icône le fait seule toutes les 5 minutes hors
enregistrement (`mento pull --auto`, rien sans `MENTO_API_TOKEN`) ; ensuite, la réunion se lit
comme les autres (`cat`, `show`, `refine`).

```bash
mento pull     # pas pendant un enregistrement ; code 1 si une transcription a échoué
```

## Enregistrer

```bash
mento start [--live | --no-live] [--with "Camille Roux"] [--prompt "…"] | pause | resume | stop [--trim] | status [--json]
```

**La qualité du transcript se joue au démarrage.** Le direct ne connaît que le contexte
qu'il a pendant la réunion : sans vocabulaire de la mission, les noms propres, sigles et
produits sortent déformés, et le transcript de référence avec. Quand tu lances une
réunion, passe dès `mento start` le vocabulaire de la mission et les participants :

```bash
mento start --with "Camille Roux, Jean Martin" --prompt "Acme, URSSAF, DSN, Marie Dupont"
```

Depuis une session qui ne tourne pas sur le poste où la réunion a lieu, et sur demande expresse de
l'utilisateur : l'outil `remote_start` du connecteur mento.cc (titre, participants, contexte). L'icône du
poste démarre l'enregistrement dans les 20 s environ, avec une notification ; relis la demande pour savoir
si elle a abouti.

Si la réunion est déjà lancée (par l'icône), fais-le juste après : `mento context "…"` et
`mento live --with "…"`. Le seul `MENTO.md` global ne suffit pas.

## Participants

À côté du vocabulaire, la liste des participants de la réunion :
- déclarés : `mento start --with "Camille Roux"` (à répéter, ou noms séparés par des
  virgules), `mento live --with …` pendant la réunion (remplace la liste), ou le champ
  Participants de la page sur mento.cc ; gardés dans `meta.json` ;
- puis les noms qui suivent `Participants :` (jusqu'à la fin de la ligne) dans le contexte
  (`MENTO.md`, `mento context "Acme, DSN. Participants : Camille Roux"`, `--prompt`).

L'utilisateur (`LOCAL_SPEAKER`) peut y figurer, il est écarté. Leurs noms servent aussi de vocabulaire.
- **Un seul participant distant** : le côté distant porte son nom, en direct et dans le
  transcript (déclaré en cours de réunion, il nomme aussi à l'arrêt les répliques
  d'avant) — sauf si l'affinage trouve plusieurs voix distantes (on ne devine pas :
  `SPEAKER_xx` restent).
- **Plusieurs** : le direct, donc le transcript à l'arrêt, dit `Interlocuteurs` ; le
  transcript affiné garde `SPEAKER_xx` ;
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
finale s'en sert aussi. Pour une mission suivie souvent, propose à l'utilisateur un `MENTO.md` dans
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
`MENTO.md` (il ne vaut que pour la suite de la réunion) : sujet, vocabulaire de la mission (30 termes au plus), et les participants
— `mento live --with "Camille Roux"`, ou `Participants : …` en fin de
`mento context` —, ce qui met leur nom sur les répliques quand il n'y en a qu'un.
`mento context` remplace l'injection précédente (pas d'ajout). Avec
`LIVE_PUSH=1`, le live part aussi sur la page de l'enregistrement sur mento.cc, où l'utilisateur
peut lire le direct et changer le contexte et les participants.

`live.txt` (dans `mento path`) grossit toutes les ~3 à 6 s avec whisperx (modèle
`LIVE_MODEL`, large-v3-turbo par défaut ; ~10 à 20 s avec `local` et voxtral) :
`[mm:ss] <LOCAL_SPEAKER>: …` / `[mm:ss] Camille Roux: …` avec un seul participant distant,
`[mm:ss] Interlocuteurs: …` sinon (`UNKNOWN` tant qu'aucun son distant n'est passé ou en
présentiel). Plusieurs interlocuteurs distants ne sont pas distingués en direct.
Pour recevoir le flux en direct, lance `mento live -f` sous l'outil Monitor (ou
en arrière-plan) : chaque ligne arrive comme un événement pendant que tu continues, et
la commande s'arrête seule une fois le stop passé et la fin transcrite. Jamais au premier plan : elle bloque jusqu'à la fin
de la réunion. Pour un coup d'œil ponctuel : `mento live` (sans `-f`). Le moteur est celui
de `TRANSCRIBE_ENGINE` : `local` et whisperx tournent sur le poste (modèle chargé une fois) ; avec
`--engine voxtral`, l'audio va chez Mistral, même réserve de confidentialité qu'en
transcription. Après `stop`, le direct devient `transcript.txt` (voir « Le transcript
d'une réunion ») ; `mento refine` pour séparer les voix.

L'utilisateur le pilote d'ordinaire par l'icône du panneau (`mento tray`).
N'arrête jamais un enregistrement en cours sans qu'il le demande.
