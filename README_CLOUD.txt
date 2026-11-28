COASTAL TRADER 1.0 — CLOUD / IPHONE DEPLOYMENT PACKAGE

This package is prepared for Render cloud hosting. Once deployed as a paid always-on
web service with a persistent disk, the paper-trading app can keep running while
your iPhone is switched off. Your iPhone is only the dashboard viewer.

WHAT IT DOES
- Reads public Kraken hourly OHLC candles for BTC/AUD and ETH/AUD.
- Simulates spot trades only. It has no live-order functionality or exchange keys.
- Stores the paper account and trade history in SQLite on the persistent disk.
- Uses a dashboard password when APP_PASSWORD is configured.
- Does not guarantee profitability; the strategy is experimental.

DEPLOYMENT SUMMARY
1. Create a private GitHub repository and upload the contents of this folder.
2. Create a Render account and connect GitHub.
3. In Render, choose New > Blueprint and select the repository containing render.yaml.
4. Render will propose a Starter web service and a 1 GB persistent disk.
5. Set APP_PASSWORD to a strong, unique password in Render's environment settings.
6. Confirm the paid service and disk costs before deploying.
7. After deployment, open the Render URL on your iPhone in Safari.
8. Use Safari Share > Add to Home Screen if you want an app-like icon.

IMPORTANT HOSTING NOTES
- Render Free services are not suitable for an always-on bot. Use the paid Starter
  service specified in render.yaml.
- Render persistent disks are paid and preserve the SQLite database through restarts.
- The app must run as a single instance because the SQLite database is on one disk.
- Never publish APP_PASSWORD in GitHub or share it in chat.
- The app currently has no real-money trading capability. Do not add exchange keys.
- A Render deploy still requires you to create/authorize the hosting and GitHub accounts
  and approve any charges. This package does not deploy itself.

ESTIMATED RENDER COST
Render currently lists the Starter service at US$7/month and persistent SSD storage at
US$0.25/GB/month. With the included 1 GB disk, budget approximately US$7.25/month,
before taxes, currency conversion or any other usage. Check the current pricing page
before confirming: https://render.com/pricing

LOCAL WINDOWS USE
You can also use the original Windows package and run_coastal_trader.bat.
