# YouTube connection and publishing

RiSoCa Clipper publishes only to YouTube. The dashboard never asks for a Google password. Google’s own screen asks you to allow the app.

## Google Cloud setup

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or choose a project.
2. Enable **YouTube Data API v3**.
3. Configure the OAuth consent screen. Add the scopes `https://www.googleapis.com/auth/youtube.upload` and `https://www.googleapis.com/auth/youtube.readonly`.
4. Create an **OAuth client ID** of type **Web application**.
5. Add this authorized redirect URI exactly:

   `http://127.0.0.1:8765/api/youtube/oauth/callback`

6. Copy the client id and client secret into the original `.env` names, `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET`. Leave `YOUTUBE_REFRESH_TOKEN` blank.

Another YouTube channel does not need a new Google Cloud app or new `.env` keys. On the existing consent screen, add that channel’s Google account as a test user. Then use **Connect another channel** and choose that account. Each channel keeps its own sign-in. The same clips stay in this project, and each channel has its own uploaded, waiting, and failed status.

Restart the dashboard after changing `.env`. The app stores the refresh token in `AI/Config/youtube-accounts.json` and `AI/Config/youtube-oauth.json`. It does not write the token back into `.env`.

## Connect an account

1. Open **YT Connect**.
2. Choose **Connect** for the account.
3. On Google’s screen, pick the channel’s Google account and allow offline access.
4. The page returns to YT Connect.

If the sign-in was granted before the channel-read scope existed, uploads still work and the page says the channel name needs a new approval. Connect that account again to show the channel title and picture.

**Disconnect** removes the saved refresh token for that slot. The client id and secret stay in `.env`. If a refresh token is still set in `.env`, remove that line and restart to finish disconnecting. A revoked or expired sign-in is shown as “sign in again.”

## Publishing

1. A finished clip already has title, description, and tags in its job folder.
2. **YT Scheduler** checks the file and the metadata.
3. Each waiting clip has an account, a time, and the text YouTube will use.
4. **Schedule on YouTube** skips a clip that already has a video id.
5. The clip is marked `uploading` and that state is saved before the file is sent.
6. YouTube receives a private video with a `publishAt` time, one hour apart.
7. The video id and watch URL are saved, and the status becomes `scheduled`.
8. A failure is saved as `failed` with YouTube’s message and no video id. **Retry** sends that clip once.
9. If YouTube reports the channel upload limit, the rest of that batch waits. It is not sent in a loop.
10. **YT Uploads** lists clips that have a video id and checks processing status when the page opens. That check is skipped for ten minutes after a successful read.

Opening **YT Scheduler** realigns waiting publish times. Opening **YT Uploads** does not.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| YouTube needs sign-in | Client id and secret are present. Use **YT Connect**. |
| Channel details need a new approval | Connect the account again so Google can grant the channel-read scope. Uploads keep using the current sign-in until then. |
| This YouTube sign-in expired | The refresh token was revoked. Connect the account again. |
| Upload limit | Wait until YouTube allows more uploads, then schedule the remaining clips. |
| YouTube is limiting requests | Quota or a temporary limit. Wait and retry. |
| Redirect mismatch | The Google client must allow `http://127.0.0.1:8765/api/youtube/oauth/callback`. |
| Dashboard says YouTube is not connected after a test run | The test shell must not leave `PYTHON_DOTENV_DISABLED=1` set when the dashboard starts. |

Tokens and client secrets are not included in the status JSON or the page.

## Tests

From the project folder, with dotenv disabled so tests do not read `.env`:

```
$env:PYTHON_DOTENV_DISABLED='1'
$env:CLIPPER_LOCAL_STANDALONE='0'
.\.venv-RISOCA\Scripts\python.exe -m unittest tests.test_youtube_schedule tests.test_dashboard_metadata tests.test_youtube_chapters
```

Remove `PYTHON_DOTENV_DISABLED` before starting the dashboard again.
