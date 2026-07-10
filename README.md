# 🚀 MT5 Bridge – WhatsApp & Telegram

Trade on **MetaTrader 5** directly from **WhatsApp** or **Telegram**.

## 🔄 Workflow

```text
📱 WhatsApp / Telegram
          │
          ▼
💬 Twilio Sandbox
          │
          ▼
🌐 ngrok Tunnel
          │
          ▼
🐍 Flask Bridge
 (Parses commands)
          │
          ▼
📄 command.txt
          │
          ▼
📈 MT5 Expert Advisor
 (Checks every 2s)
          │
          ▼
✅ Trade Executed
```

## ⚡ How It Works

* 📱 Send a trading command.
* 💬 Twilio receives the message.
* 🌐 ngrok forwards it to Flask.
* 🐍 Flask saves the command to `command.txt`.
* 📈 MT5 EA reads the file every **2 seconds**.
* 🚀 The trade is executed automatically.
