# Free deploy on Render (no credit card)

This guide puts SalonFlow online for free at `https://<your-name>.onrender.com`, using four
free services. None of them asks for a credit card.

| Service | What it does for SalonFlow | Free plan |
|---|---|---|
| [Render](https://render.com) | runs the app (Django, gunicorn, Celery) from this GitHub repo | 512 MB RAM, sleeps after 15 idle minutes |
| [Neon](https://neon.com) | PostgreSQL database, with pgvector | 0.5 GB storage, pauses when idle |
| [Redis Cloud](https://redis.io/try-free/) | Redis for Celery and the cache | 30 MB, 30 connections |
| [Resend](https://resend.com) | sends booking emails over HTTPS (Render's free plan blocks SMTP) | 3,000 emails a month, 100 a day |

```
Visitor ─► Render (HTTPS) ─► one container: docker/single-container.sh
                                ├─ gunicorn (Django)          ─► Neon Postgres
                                └─ Celery worker + beat        ─► Redis Cloud
                                                               ─► Resend (email)
```

The setup is described in [`render.yaml`](../render.yaml). It takes about 30 minutes, most of
it waiting. Keep a text file open while you work: you will collect **three secrets** in it
(a database URL, a Redis URL and an API key) and paste them into Render at the end.

> **Never commit these secrets** or paste them anywhere public. They only go into Render.

---

## Step 1: Neon (database)

1. Go to <https://neon.com> and click **Sign up**. Signing in with GitHub is the quickest.
2. Create a project:
   - **Project name:** `salonflow`
   - **Postgres version:** the default is fine (16 or newer).
   - **Region:** **AWS Europe Central 1 (Frankfurt)**. Render will run in Frankfurt too, and
     keeping them close makes the site faster.
3. On the project dashboard click **Connect**. In the box that opens:
   - Leave the branch `main`, database `neondb` and role as they are.
   - **Turn off "Connection pooling".** The app keeps its own connections and runs migrations,
     which works best with the direct connection.
   - Copy the connection string. It looks like this:
     ```
     postgresql://neondb_owner:AbC123...@ep-cool-name-123456.eu-central-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require
     ```
     The host must **not** contain `-pooler`. If it does, pooling is still on.
4. Save it in your text file as **`DATABASE_URL`**.

You don't need to create any tables or extensions. When the app starts it runs its migrations,
which turn on the `vector` (pgvector) and `btree_gist` extensions. Neon supports both.

## Step 2: Redis Cloud (Redis)

1. Go to <https://redis.io/try-free/> and sign up (Google or GitHub sign-in works).
2. Create a database and choose the **Free** plan (30 MB). For the cloud and region, pick
   **AWS** and **Europe (Frankfurt) eu-central-1**. Give it any name, for example `salonflow`.
3. Open the database page and find two things:
   - **Public endpoint**, for example `redis-12345.c300.eu-central-1-1.ec2.redns.redis-cloud.com:12345`.
     That is `host:port`.
   - **Default user password**, in the *Security* section. Click the eye icon, then copy it.
4. Build the URL from them like this, with no spaces:
   ```
   redis://default:<password>@<public endpoint>
   ```
   For example: `redis://default:Xy9...Qz@redis-12345.c300.eu-central-1-1.ec2.redns.redis-cloud.com:12345`
5. Save it as **`REDIS_URL`**.

## Step 3: Resend (email)

1. Go to <https://resend.com> and sign up. Remember which email address you use: see the note
   below.
2. In the left menu open **API Keys** and click **Create API Key**.
   - **Name:** `salonflow-render`
   - **Permission:** *Sending access*
3. Copy the key (it starts with `re_`). Resend shows it only once.
4. Save it as **`RESEND_API_KEY`**.

> **Note:** until you verify a domain you own in Resend, emails can only be sent **from**
> `onboarding@resend.dev` and only **to the email you signed up with**. That is enough for a
> demo: book an appointment with your own email to see the confirmation arrive. The demo
> salon's clients have no email addresses, so nobody else is ever mailed. An `onrender.com`
> address can't be verified; you would need your own domain for that.

## Step 4: Render (the app)

1. Go to <https://render.com> and click **Get Started**. Sign up **with GitHub**, so Render
   can see your repositories.
2. In the Render dashboard click **New +** → **Blueprint**.
3. Connect the **SalonFlow** repository. If it isn't listed, click *Configure account* and give
   Render access to it.
4. Render reads `render.yaml` and shows one service, **salonflow** (free, Frankfurt). Choose
   the `main` branch.
5. Render now asks for the three values marked as secret. Paste them from your text file:
   - `DATABASE_URL`: the Neon string from step 1
   - `REDIS_URL`: the Redis URL from step 2
   - `RESEND_API_KEY`: the Resend key from step 3

   Everything else (secret key, email sender, worker sizes) is already set by `render.yaml`.
6. Click **Apply** (or **Deploy Blueprint**). The first build takes about 5–10 minutes: it
   builds the CSS and the Docker image, runs the migrations and creates the demo salon.
7. When the service shows **Live**, open the address at the top of its page, for example
   `https://salonflow-abcd.onrender.com`.

### Try it

| What | Where | Login |
|---|---|---|
| Booking page (Georgian / English) | `/s/demo/book/` · `/en/s/demo/book/` | — |
| Owner dashboard | `/dashboard/` | `demo` / `salonflow-demo` |
| Staff view | `/dashboard/` | `demo-staff` / `salonflow-demo` |

### Optional: an admin login for `/admin/`

The free plan has no shell, so the start script can create the admin user for you:

1. On the service page open **Environment** → **Add Environment Variable** and add:
   - `DJANGO_SUPERUSER_USERNAME`: for example `lizi`
   - `DJANGO_SUPERUSER_PASSWORD`: a long password (not one you use anywhere else)
   - `DJANGO_SUPERUSER_EMAIL`: optional
2. Click **Save, rebuild, and deploy**. The user is created once; later restarts leave it as it is.

### Optional: a different demo password

Add `DEMO_PASSWORD` in **Environment** *before the first deploy*. The demo logins are created
with it the first time the app starts.

---

## What to expect on the free plan

- **The site sleeps** after 15 minutes without visitors. The next visit wakes it, which takes
  about a minute. Open the site a minute before you show it to someone.
- **Reminders and emails only go out while the site is awake**, because Celery runs in the same
  container. Booking confirmations are sent right after a booking, so those always work.
- **Reminders are checked every 15 minutes** (`REMINDER_DISPATCH_INTERVAL_SECONDS=900`) instead
  of every 5, so Neon's free database can pause between checks.
- **Every push to `main` redeploys** automatically (`autoDeploy: true`).
- The AI assistant uses the built-in fake providers. To use real models, add
  `ASSISTANT_LLM_BACKEND`, `ASSISTANT_EMBEDDING_BACKEND`, `ANTHROPIC_API_KEY` and
  `VOYAGE_API_KEY` in **Environment** (see `.env.prod.example`), then run a deploy.

## If something goes wrong

Open the service in Render and click **Logs**. The most common problems:

| Log message | Fix |
|---|---|
| `Database not reachable` or `password authentication failed` | `DATABASE_URL` is wrong. Copy it again from Neon (step 1) and check it has no spaces or quotes. |
| `Error 111 connecting` / `invalid username-password pair` (Redis) | `REDIS_URL` is wrong. Check the `redis://default:` start, the password and the port. |
| `max number of clients reached` | Redis Cloud's 30-connection limit. Set `GUNICORN_WORKERS` to `1` in **Environment**. |
| `Invalid HTTP_HOST header` | You added your own domain. Add a `DOMAIN` variable with it (for example `book.example.com`). |
| Emails don't arrive | Check the Resend dashboard → **Emails**. Without a verified domain, only your own sign-up email can receive them. |
| Out of memory / restarts | Set `GUNICORN_WORKERS` to `1`. |

For a server you control (no sleeping, full Docker Compose stack with Caddy), see
[deploy.md](deploy.md).
