# Set up a Matrix bot

Matrix has no separate bot accounts: a bot is an ordinary user. This guide registers that user on matrix.org, gets an access token for it, puts it in a room, and checks the connection with Chatom's examples. Any homeserver works the same way; replace `matrix.org` with yours.

## Create the account

Open [Element](https://app.element.io/#/register) in a private browser window, so you stay signed in to your own account elsewhere, and select **Create account**. Keep `matrix.org` as the host or pick your homeserver, then choose the bot's username and password and finish the server's sign-up steps.

![Element's Create account page](../img/onboarding/matrix/register.webp)

Open **Settings** → **Account** and set a **Display Name**, which is how the bot appears in rooms.

![Account settings with the display name set to Chatom Bot](../img/onboarding/matrix/display-name.webp)

## Get an access token

Log in once through the client-server API to get a token tied to its own device. Choosing the `device_id` keeps later logins on the same device instead of adding a new one each time:

```bash
curl -s -X POST https://matrix-client.matrix.org/_matrix/client/v3/login \
  -H "Content-Type: application/json" \
  -d '{
    "type": "m.login.password",
    "identifier": {"type": "m.id.user", "user": "chatom-bot"},
    "password": "<password>",
    "device_id": "CHATOMBOT",
    "initial_device_display_name": "chatom"
  }'
```

Keep the `access_token` from the response in your secret store, along with the `device_id`. Use a different `device_id` on each machine that runs the bot, since each device keeps its own encryption keys. A token from Element's own **Help & About** page does not work: that device's keys belong to the browser session.

## Put the bot in a room

Chatom reads and posts in both encrypted and unencrypted rooms. In Element, signed in as yourself, create a room. In an encrypted room the bot can read only messages whose keys were shared with its device, which normally means messages sent after it joined.

![Create a private room with encryption switched off](../img/onboarding/matrix/new-room.webp)

Invite the bot from the room's composer:

```text
/invite @chatom-bot:matrix.org
```

The bot does not accept invites by itself. Sign in to Element as the bot and select **Accept**.

![The bot's view of the invite](../img/onboarding/matrix/accept-invite.webp)

Copy the room id from the room's **Settings** → **Advanced**. The examples take the id, or an alias such as `#chatom-test:matrix.org` if the room has one.

## Connect with Chatom

```bash
pip install chatom matrix-sdk-python
```

```python
import os

from chatom.matrix import MatrixBackend, MatrixConfig

backend = MatrixBackend(
    config=MatrixConfig(
        homeserver="https://matrix.org",
        user_id="@chatom-bot:matrix.org",
        access_token=os.environ["MATRIX_ACCESS_TOKEN"],
        device_id="CHATOMBOT",
        store_path=os.path.expanduser("~/.local/share/chatom/matrix"),
    )
)
```

`device_id` is required with an access token. You can pass `password` instead of a token, and Chatom logs in when it connects. `store_path` is a directory on local disk where Chatom keeps the device's encryption keys and the login session; later connects restore the session from it, so the bot stays on the same device.

## Verify the device

Element marks the bot's device as unverified until the account cross-signs it, and clients that exclude unverified devices do not share room keys with it. If the account has a recovery key, which Element shows under **Settings** → **Encryption**, pass it as `recovery_key` and the device signs itself when it connects.

## Check the setup

```bash
export MATRIX_HOMESERVER=https://matrix.org
export MATRIX_USER_ID=@chatom-bot:matrix.org
export MATRIX_ACCESS_TOKEN=...
export MATRIX_DEVICE_ID=CHATOMBOT
export MATRIX_STORE_PATH=~/.local/share/chatom/matrix
export MATRIX_TEST_ROOM='!roomid'
export MATRIX_TEST_USER_ID=@you:matrix.org

python -m chatom.examples.basic_connection --backend matrix
python -m chatom.examples.send_message --backend matrix
python -m chatom.examples.listen_for_messages --backend matrix --timeout 60
```

`send_message` posts a greeting in the room. While `listen_for_messages` runs, send `!ping`, `!help`, or `!dm` in the room and the bot answers.

![Chatom Bot's greeting and its reply to !ping](../img/onboarding/matrix/bot-reply.webp)
