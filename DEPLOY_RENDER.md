Render deployment steps

1. Create a Render account: https://render.com

2. Create a new Web Service (Connect your Git repo) or manual deploy:
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `gunicorn webapp:app`

3. Create a Postgres database in Render (Managed Database) and note the DATABASE_URL provided.

4. In your Render Service settings, add an Environment Variable:
   - `DATABASE_URL` = the Postgres URL from the managed DB

5. Deploy. The app will use Postgres when `DATABASE_URL` is set. For local development, no change: the app still works with the existing `english.db` SQLite file.

Notes / caveats:
- SQLite is not suitable for serverless or multiple-instance deployments. Use the managed Postgres provided by Render for persistence.
- After deploying, you can run a one-off migration by connecting to the instance and calling `python -c "from production_db import init_db; init_db()"` if needed, but the app calls `init_db()` on start.

If you want, I can:
- Add a `render.yaml` manifest for infra-as-code.
- Create a small script to migrate existing SQLite data into Postgres.
