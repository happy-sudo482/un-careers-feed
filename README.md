# UN Careers feed

Every day a GitHub Actions job fetches all open posts on careers.un.org and saves them to `un_careers.json`.
Massimo's UN Job Board (Google Sheets + Apps Script) reads that file, because careers.un.org blocks requests from Google's servers.

- To run it by hand: **Actions** tab > **Fetch UN Careers jobs** > **Run workflow**.
- If it fails, GitHub emails the repository owner.
