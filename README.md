# Fryeburg flood alerts

Pushes NWS flood alerts for Fryeburg, ME to a phone, including base-level Flash
Flood Warnings that do not trigger Wireless Emergency Alerts.

**This is a backup, not a primary warning source.** GitHub can delay or skip
scheduled runs. Keep Wireless Emergency Alerts on and use a NOAA Weather Radio.

## Setup

1. Create a **public** repository and add these files, including `.github/`.
2. Install the **ntfy** app and subscribe to a long, random topic name, such as
   the output of `openssl rand -hex 16`. Anyone who knows the name can read or
   send to it, so don't put it in the code.
3. In the repository, open Settings > Secrets and variables > Actions and add
   `NTFY_TOPIC` with that name.
4. Optional email copy: add `GMAIL_USER` and `GMAIL_APP_PASSWORD` (a Google app
   password), plus `EMAIL_TO` if it should go to another address.
5. Actions > Flood alerts > Run workflow, with the test box ticked.
6. In Android's settings for ntfy, let max-priority notifications override Do
   Not Disturb, and exempt the app from battery optimization.

## Behavior

- Scheduled every 5 minutes. While any flood product is active for the point, a
  run stays up for 55 minutes and checks every 30 seconds.
- Pushes when an alert is new, upgraded, extended or ended early.
- A low-priority check-in arrives weekly. If it stops, the scanner has stopped.
- GitHub turns off schedules after 60 days without repository activity.
  Re-enable the workflow from the Actions tab.

Edit `EVENTS`, `LAT` and `LON` at the top of `flood_alerts.py` to change what it
watches. Run the tests with `python3 -m unittest discover tests`.
