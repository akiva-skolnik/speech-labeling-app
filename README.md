# Speech labeling app

A small web app (FastAPI + SQLite + plain JS) for family and friends to transcribe one person's recordings, for
training a personal speech recognizer (see [atypical-speech-asr](https://github.com/akiva-skolnik/atypical-speech-asr)). It is in Hebrew (RTL), made
for phones, and needs no accounts.

- One clip at a time: play it, read the model's suggestion, fix it, save. Or mark **skip** (not understood) or **not
  the speaker**.
- **Queue order:** new real-use clips first, then clips where the model is half sure (fast to correct and useful),
  then confident ones, then the rest. `"order": "duration"` sorts shortest first instead.
- **Filters** by source folder (`?src=`) and by WhatsApp chat (`?chat=`, if WhatsApp metadata is loaded).
- **Back button** returns to the previous clip with its saved label; `?file=<path>` opens one clip (shareable).
- Review mode, label history (who saved what, when), and an export of all labels.
- On each card: the speaker's name, the app a phone recording came from, and WhatsApp context (chat, the messages
  before it) when available.

## Run

```bash
cp config.example.json config.json     # then edit it (see below)
pip install -r requirements.txt
LABELING_CONFIG=config.json uvicorn app.main:app --port 8000
```

Docker (the DB and audio stay outside the image):

```bash
docker build -t speech-labeler .
docker run -d --name speech-labeler --restart unless-stopped -p 8000:8000 \
  -v $(pwd)/audio:/app/audio -v $(pwd)/data:/app/data speech-labeler
```

Put it behind HTTPS (a reverse proxy) if it is reachable from outside: the recordings are private.

## Config (`config.json`)

| key | meaning |
|---|---|
| `audio_folders` | where clips live; each subfolder is a "source", e.g. `audio/whatsapp_1/…`, `audio/phone_1/…` |
| `queue_folders` | which sources are in the labeling queue |
| `labels_path` | the SQLite DB (created if missing). Clip paths are stored as `<source>/<relative path>` |
| `suggestions_path` | CSV files with the model's text per clip: `file,finetuned,confidence[,source,chat]`. `file` is the bare file name. The first file that has a clip wins. `confidence` (0–1) drives the queue order. `source` = `keyboard:<app package>` marks a phone-app recording. |
| `display_name`, `speaker_gender` | the speaker's name and gender (`f`/`m`) for the page's texts |
| `order` | `confidence_mid` (default above) or `duration` |
| `scan_audio` | register new audio files on startup |

On shutdown the app writes everything into the one DB file (no `-wal` left behind), so `data/labels.db` can be
copied as is once the app is stopped.

## Using the labels

`GET /api/labels/export`, or read the `labels` table directly: `file, fix_text, skip, not_her, notes, labeler,
updated_at`. Skip and not-the-speaker rows shouldn't be used for training.

## License

MIT (see LICENSE).
