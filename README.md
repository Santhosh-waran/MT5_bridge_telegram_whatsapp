# MT5_bridge_telegram_whatsapp

Your WhatsApp
     ↓
Twilio Sandbox (+1 415 523 8886)
     ↓  (calls your webhook)
ngrok (https://abc123.ngrok-free.app/webhook)
     ↓  (tunnels to your PC)
Flask Bridge (localhost:5000)
     ↓  (parses command, writes file)
MT5_Bridge\command.txt
     ↑  (EA polls every 2 seconds)
MT5 EA → Executes Trade 🚀
