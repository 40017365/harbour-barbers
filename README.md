# Harbour & Co. Barbers – Flask website

Public site (services, hours, booking form) plus a staff admin panel at `/admin`.

## Run locally
    pip install -r requirements.txt
    ADMIN_PASSWORD="choose-a-strong-one" SECRET_KEY="long-random-string" python app.py
Open http://127.0.0.1:5000 – log in at /admin with username `admin`.
The admin password is set on first run (default `changeme123` – change it!).

## Deploy
Works on PythonAnywhere, Render or any host that runs Flask:
`gunicorn app:app`. Set SECRET_KEY and ADMIN_PASSWORD as environment variables.
The SQLite database is created automatically in `instance/shop.db` (back this up).

## Notes
Passwords are hashed, forms have CSRF protection, database queries are parameterised.
Not included yet: login rate limiting, email notifications, image uploads.

## Confirmation emails
Customers get an email when they request a booking, and another when you click Confirm in the admin panel.
With no settings, emails are printed in the terminal so you can test. To send real emails, set:

    SMTP_HOST=smtp.gmail.com      (or your email provider's SMTP server)
    SMTP_PORT=587
    SMTP_USER=you@example.com
    SMTP_PASSWORD=your-app-password
    MAIL_FROM="Harbour & Co. <you@example.com>"
    SHOP_PHONE="01234 567890"

Gmail needs 2-step verification on and an "App password" (not your normal password).
For a real client, a transactional email service (Brevo, Resend, Mailgun) is more reliable than Gmail.