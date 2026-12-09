"""Deliver public birthday digests through configured channels."""
import html
import json
import logging
import os
import smtplib
import ssl
import urllib.parse
import urllib.request
from email.message import EmailMessage

from anime_bday.run_store import child, run_directory

log = logging.getLogger(__name__)


def _post(url, payload):
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        body = json.load(response)
        if body.get("ok") is False or body.get("errcode", body.get("code", 0)) != 0:
            raise RuntimeError("Webhook delivery rejected")


def _webhooks(text, http_post, result):
    channels = (
        ("WEBHOOK_FEISHU_URL", {"msg_type": "text", "content": {"text": text}}),
        ("WEBHOOK_WECHAT_URL", {"msgtype": "text", "text": {"content": text}}),
        ("WEBHOOK_DINGTALK_URL", {"msgtype": "text", "text": {"content": text}}),
    )
    targets = [(key, os.getenv(key), body) for key, body in channels]
    token, chat = os.getenv("WEBHOOK_TELEGRAM_BOT_TOKEN"), os.getenv("WEBHOOK_TELEGRAM_CHAT_ID")
    if token and chat:
        targets.append(("telegram", f"https://api.telegram.org/bot{token}/sendMessage", {"chat_id": chat, "text": text}))
    for channel, url, payload in targets:
        if url:
            try:
                http_post(url, payload)
                result["webhooks_sent"] += 1
            except Exception:
                result["errors"].append(channel)
                log.warning("Notification delivery failed for %s", channel)


def _mail_message(entries, subscriber, site, sender, subject):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, subscriber["email"], subject
    body = []
    plain = []
    attachments = []
    for index, item in enumerate(entries):
        title = html.escape(item["title"])
        link = f"{site}/#/character/{item['character_id']}" if site else ""
        heading = f'<a href="{html.escape(link, quote=True)}">{title}</a>' if link else title
        body.append(f'<h2>{heading}</h2>')
        body.append("<p>" + html.escape(item["description"]) + "</p><p>" + html.escape(item["copy"]) + "</p>")
        plain.append(f"{item['title']}\n{item['description']}\n{item['copy']}\n{link}")
        if item.get("thumb"):
            cid = f"thumb-{index}@anime-bday"
            body.append(f'<img src="cid:{cid}" alt="{title}" width="240">')
            attachments.append((cid, item["thumb"]))
    if site and subscriber["unsubscribe_token"]:
        query = urllib.parse.urlencode({"token": subscriber["unsubscribe_token"]})
        url = f"{site}/api/unsubscribe?{query}"
        msg["List-Unsubscribe"] = f"<{url}>"
        body.append(f'<p><a href="{html.escape(url, quote=True)}">退订每日邮件</a></p>')
        plain.append(url)
    msg.set_content("\n\n".join(plain))
    msg.add_alternative("\n".join(body), subtype="html")
    html_part = msg.get_payload()[-1]
    for cid, path in attachments:
        html_part.add_related(path.read_bytes(), maintype="image", subtype="webp", cid=f"<{cid}>")
    return msg


def _deliver(entries, subscribers, site, subject, channel, smtp_factory, http_post):
    result = {"emails_sent": 0, "webhooks_sent": 0, "errors": []}
    if not entries:
        return result
    if channel in ("webhook", "all"):
        text = "\n\n".join(f"{e['title']}\n{e['copy']}" + (f"\n{site}/#/character/{e['character_id']}" if site else "")
                           for e in entries)
        _webhooks(text, http_post or _post, result)
    host = os.getenv("SMTP_HOST")
    if channel in ("email", "all") and host and subscribers:
        sender = (os.getenv("SMTP_FROM") or "").strip() or (os.getenv("SMTP_USER") or "").strip()
        if not sender:
            log.warning("Set SMTP_FROM or SMTP_USER before sending email")
            result["errors"].append("smtp_from_missing")
            return result
        if not site:
            log.warning("Set notify.site_url for character and unsubscribe links")
            if any(sub["unsubscribe_token"] for sub in subscribers):
                result["errors"].append("site_url_missing")
                return result
        port = int(os.getenv("SMTP_PORT") or 465)
        factory = smtp_factory or (smtplib.SMTP_SSL if port == 465 else smtplib.SMTP)
        try:
            with factory(host, port, timeout=15) as smtp:
                if port != 465:
                    smtp.starttls(context=ssl.create_default_context())
                if os.getenv("SMTP_USER"):
                    smtp.login(os.environ["SMTP_USER"], os.getenv("SMTP_PASS", ""))
                for sub in subscribers:
                    try:
                        smtp.send_message(_mail_message(entries, sub, site, sender, subject))
                        result["emails_sent"] += 1
                    except Exception:
                        result["errors"].append("email")
        except (OSError, smtplib.SMTPException):
            result["errors"].append("smtp")
    return result


def send_daily_notifications(db, *, target_date, site_url="", smtp_factory=None, http_post=None):
    site = (site_url or db.cfg.notify.site_url).rstrip("/")
    with db.connection() as conn:
        rows = conn.execute("""SELECT r.id,r.character_id,r.social_copy_zh,c.name_zh,c.name_full,
                            c.description_zh,c.series_zh,p.thumb_path FROM runs r
                            JOIN characters c ON c.id=r.character_id JOIN panels p ON p.run_id=r.id
                            WHERE r.published=1 AND r.date_str=? AND p.visibility='public'
                            AND p.status IN ('mock','generated') ORDER BY r.created_at DESC,r.id DESC,p.panel_index""",
                            (str(target_date),)).fetchall()
        subs = conn.execute("SELECT email,unsubscribe_token FROM email_subscribers WHERE is_active=1").fetchall()
    entries = {}
    for row in rows:
        if row["character_id"] in entries:
            continue
        thumb = child(run_directory(db, row["id"]), row["thumb_path"]) if row["thumb_path"] else None
        entries[row["character_id"]] = dict(character_id=row["character_id"], title=row["name_zh"] or row["name_full"],
            description=" · ".join(filter(None, (row["series_zh"], row["description_zh"]))),
            copy=row["social_copy_zh"], thumb=thumb if thumb and thumb.is_file() else None)
    return _deliver(entries.values(), subs, site, f"{target_date} 角色生贺", "all", smtp_factory, http_post)


def send_test_notification(db, *, channel="all", to_email="", smtp_factory=None, http_post=None):
    if channel not in ("email", "webhook", "all"):
        raise ValueError("Unknown notification channel")
    entries = [dict(character_id="", title="生日通知测试", description="", copy="测试推送")]
    recipients = [dict(email=to_email, unsubscribe_token="")] if to_email else []
    return _deliver(entries, recipients, db.cfg.notify.site_url.rstrip("/"), "生日通知测试", channel,
                    smtp_factory, http_post)
