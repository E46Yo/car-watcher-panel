# Car Watcher

Checks AutoTrader and Gumtree every few minutes and sends new cars that match your searches to Telegram.

## 1. Install Python (Windows, once)
Download it from https://www.python.org/downloads/. On the first install screen, **tick "Add python.exe to PATH"**.

## 2. Make your Telegram bot (2 minutes)
1. In Telegram, search for **@BotFather** (it has a blue tick) and press Start.
2. Send `/newbot`, then pick a name and a username ending in `bot` (e.g. `my_car_finder_bot`).
3. BotFather replies with a **token** that looks like `7123456789:AAH...`. Paste it into `config.yaml` as `bot_token`.
4. Open your new bot in Telegram and press **Start** (or send it "hi").

## 3. Set up on Windows
1. Unzip this folder somewhere, e.g. `Documents\car-watcher`.
2. Double-click **setup_windows.bat**.
3. Double-click **get_chat_id.bat** and copy the number into `config.yaml` as `chat_id`.
4. Double-click **test.bat**. It checks each search once and lists what it found, marking which ads match. It also sends you a Telegram test message.
5. If that looks right, double-click **run.bat** and leave the window open. Close the window to stop it.

On a search's first check, the watcher looks a few pages deep and sends everything already listed as one list. After that, you get an alert for each new ad. If lots arrive at once, they come as one list instead.

## 4. Put the control panel online (GitHub Pages, free, about 5 minutes)
The panel is a single page, `index.html`. GitHub hosts it for free.

1. Sign up at https://github.com (free).
2. Click **+** (top right) → **New repository**. Name it `car-watcher-panel`, leave it **Public**, and click **Create repository**.
3. On the next page, click **uploading an existing file**. Drag in `index.html` , then click **Commit changes**.
4. Go to **Settings** → **Pages** (left menu). Under "Branch", pick **main** and **/(root)**, then click **Save**.
5. After a minute or two, a link like `https://YOURNAME.github.io/car-watcher-panel/` appears at the top of that page. Paste it into `config.yaml` as `panel_url`.
6. Restart `run.bat`. A **🚗 Control panel** button appears at the bottom of your Telegram chat with the bot.

Your searches and finds are **not** stored on GitHub. They travel inside the button's link, after the `#`, and that part never gets sent to GitHub. All GitHub holds is the blank page.

**Using it**
- **Finds**: the cars it has alerted you about. Tap one to open the listing.
- **Searches**: add, edit or delete searches. When you're done, tap **Save changes**. The panel closes, and the bot replies "✅ Saved".
- **Status**: when it last checked, and whether each site is working or failing.
- The panel shows a snapshot from your last alert or message. Send **/panel** to the bot for a fresh one, or **/status** for a quick text summary.

## 5. Change what it looks for (without the panel)
Before you first save from the panel, searches live in `config.yaml`. After that they live in `searches.json`. Each search has three parts:
- **Site filters** (`autotrader:` / `gumtree:`): the sites narrow the results down first.
- **`match_any`**: an alert is sent only if the title contains at least one of these words.
- **`exclude`**: an ad containing any of these words is never sent.

To add another search, copy a whole block that starts with `- name:`.

## 6. Moving to a Raspberry Pi
1. Set up the Pi with Raspberry Pi OS (the "Lite" version is fine) and connect it to your internet.
2. Copy this whole folder onto the Pi, including your filled-in `config.yaml` (and `searches.json` and `seen.db` if they exist, so it keeps your searches and doesn't re-alert old ads). A USB stick or `scp` both work.
3. On the Pi, run:
   ```
   cd car-watcher
   bash setup_pi.sh
   ```
That's it. The watcher runs in the background and starts on its own after a reboot.

## If something breaks
- `watcher.log` lists everything it did.
- If a site fails 5 times in a row, you get a Telegram warning, and another message once it's working again.
- If Gumtree can't be read, the page is saved to `debug/gumtree_last_page.html`. Send that file to Claude so it can fix the reader.

## Updating
Send **/update** to your bot. It downloads the latest version from your GitHub repository, checks it, swaps in the new files and restarts itself. It never touches `config.yaml`, `searches.json` or `seen.db`, and the old files are kept in `backup/` just in case. The bot also messages you when an update is available. Send **/version** to see which version you're running.

## Re-running a search
Send **/rerun Scrap BMW Hunt** (any part of the name works), or open the search in the panel and tap **🔁 Save & re-run now**. It checks 5 pages deep on each site and sends every car that matches right now as one list, with 🆕 next to any it hadn't sent you before.
