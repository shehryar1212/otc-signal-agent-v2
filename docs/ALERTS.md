# Phone alerts

## Quickest: ntfy (free, no account)

1. Install the **ntfy** app and subscribe to a private topic name, for example `otc-` plus 16 random letters.
   Anyone who knows the name can read it. `python -m otc_agent test-alert` suggests one.
2. Put it in `.env`: `OTC_NTFY_TOPIC=...`
3. Run `python -m otc_agent test-alert`. It sends a real message, prints the receipt, then reads the message back
   from the ntfy server.

## Telegram

1. In Telegram, open @BotFather, send `/newbot` and put the token in `.env` as `OTC_TELEGRAM_TOKEN`.
2. Run `python -m otc_agent telegram-setup`, send your bot any message, and copy the chat ID line it prints.
3. Run `python -m otc_agent test-alert --confirm`. Press the button in the chat. That proves the message reached a person.

## What "Accepted" means

The service took the message and returned its own ID. The dashboard lists every attempt with that ID, the time taken or
the exact error. "Accepted" does not prove the phone rang; only the Telegram button does.

* Channels are independent. If Telegram fails, ntfy and the webhook still send.
* Busy or broken services are retried up to three times, but never past the entry time.
* A request that got no answer is not repeated, because it may have arrived.
