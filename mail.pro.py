import os
import re
import time
import email
import html
import json
import logging
import logging.handlers
from collections import defaultdict
from email.header import decode_header
from email.utils import parseaddr, parsedate_to_datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from email.mime.application import MIMEApplication

from imapclient import IMAPClient

PAUSE_SECONDS = 0.5
EMAIL_RE = re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+')

logger = logging.getLogger("mail.pro")


# *************************************************************************************************
# ЛОГИРОВАНИЕ
# *************************************************************************************************
def setup_logging(log_dir="/data/archive"):
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "mail.pro.log")

    logger.setLevel(logging.DEBUG)

    console_fmt = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
    )
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    console.setFormatter(console_fmt)
    logger.addHandler(console)

    file_fmt = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(file_fmt)
    logger.addHandler(file_handler)

    logger.info(f"Логирование настроено. Файл: {os.path.abspath(log_file)}")
    return log_file


# *************************************************************************************************
# УТИЛИТЫ
# *************************************************************************************************
def _truncate_bytes(text, max_bytes):
    b = text.encode('utf-8')
    if len(b) <= max_bytes:
        return text
    return b[:max_bytes].decode('utf-8', errors='ignore')


def safe_filename(text, max_len=60, max_bytes=200):
    text = str(text)
    text = "".join(c for c in text if c.isalnum() or c in (' ', '-', '_', '.', '@')).strip()
    if not text:
        return "no_subject"
    if len(text) > max_len:
        root, ext = os.path.splitext(text)
        if ext and len(ext) <= 15:
            keep = max_len - len(ext)
            text = root[:max(keep, 1)] + ext
        else:
            text = text[:max_len]
    if len(text.encode('utf-8')) > max_bytes:
        root, ext = os.path.splitext(text)
        if ext and len(ext) <= 15:
            ext_bytes = len(ext.encode('utf-8'))
            root_bytes = max(max_bytes - ext_bytes, 1)
            text = _truncate_bytes(root, root_bytes) + ext
        else:
            text = _truncate_bytes(text, max_bytes)
    return text if text else "no_subject"


def safe_decode_header(header_value):
    if not header_value:
        return "Без_темы"
    try:
        decoded_list = decode_header(header_value)
        result = ""
        for part, encoding in decoded_list:
            if isinstance(part, bytes):
                if encoding and "unknown" in encoding.lower():
                    encoding = 'cp1251'
                try:
                    result += part.decode(encoding or 'utf-8', errors='ignore')
                except Exception:
                    result += part.decode('utf-8', errors='ignore')
            else:
                result += str(part)
        return result
    except Exception:
        return str(header_value)


def is_connection_error(exc):
    s = str(exc).lower()
    return any(x in s for x in (
        "10053", "10054", "socket", "timeout", "eof", "logout",
        "illegal in state", "connection reset", "broken pipe",
        "server shutting down", "shutting down", "too many", "rate limit"
    ))


def build_unique_path(path):
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    counter = 1
    while True:
        candidate = f"{root}_{counter}{ext}"
        if not os.path.exists(candidate):
            return candidate
        counter += 1


def extract_address(raw_header):
    if not raw_header:
        return "", ""
    raw_header = str(raw_header)
    name, addr = parseaddr(raw_header)
    name = safe_decode_header(name) if name else ""
    addr = (addr or "").strip().lower()
    if addr and '@' in addr:
        return addr, name.strip()
    m = EMAIL_RE.search(raw_header)
    if m:
        return m.group(0).lower(), name.strip()
    return "", name.strip()


def resolve_contact(msg, my_email):
    from_raw = msg.get('From', '')
    to_raw = msg.get('To', '')
    cc_raw = msg.get('Cc', '')
    from_addr, from_name = extract_address(from_raw)
    to_addr, to_name = extract_address(to_raw)
    cc_addr, cc_name = extract_address(cc_raw)
    if not from_addr and ',' in str(from_raw):
        from_addr, from_name = extract_address(str(from_raw).split(',')[0])
    if not to_addr and ',' in str(to_raw):
        to_addr, to_name = extract_address(str(to_raw).split(',')[0])
    if not cc_addr and ',' in str(cc_raw):
        cc_addr, cc_name = extract_address(str(cc_raw).split(',')[0])
    my = my_email.lower()
    if from_addr and my not in from_addr:
        contact = from_addr
    elif to_addr and my not in to_addr:
        contact = to_addr
    elif cc_addr and my not in cc_addr:
        contact = cc_addr
    else:
        candidate = from_name or to_name or cc_name
        if not candidate:
            candidate = re.sub(r'[<>]', '', str(from_raw or to_raw or cc_raw)).strip()
        contact = candidate if candidate else "unknown_contact"
    return contact, from_addr, to_addr


def make_unique_unknown_contact(msg, contact):
    if contact != "unknown_contact":
        return contact
    tag = safe_filename(
        str(msg.get('From', '')) + "_" + str(msg.get('To', '')) + "_" + str(msg.get('Subject', '')),
        30
    )
    return f"unknown_contact_{tag}" if tag else "unknown_contact"


def get_attachments_and_body(msg):
    body_text = ""
    attachments = []
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            content_disposition = str(part.get("Content-Disposition") or '')
            filename = part.get_filename()
            is_attachment = (
                "attachment" in content_disposition.lower()
                or (filename is not None and content_type not in ("text/plain", "text/html"))
            )
            if is_attachment:
                data = part.get_payload(decode=True)
                if not data:
                    continue
                if filename:
                    name = safe_decode_header(filename)
                else:
                    ext_map = {
                        "image/jpeg": ".jpg", "image/png": ".png",
                        "image/gif": ".gif", "application/pdf": ".pdf",
                        "application/zip": ".zip",
                    }
                    name = "attachment" + ext_map.get(content_type, ".bin")
                attachments.append((name, data))
            elif content_type == "text/plain":
                try:
                    payload = part.get_payload(decode=True)
                    if payload:
                        body_text += payload.decode('utf-8', errors='ignore')
                except Exception:
                    pass
    else:
        try:
            payload = msg.get_payload(decode=True)
            if payload:
                body_text = payload.decode('utf-8', errors='ignore')
        except Exception:
            pass
    return body_text, attachments


def _sort_key(m):
    try:
        d = parsedate_to_datetime(m['date'])
        if d is not None and d.tzinfo is not None:
            d = d.replace(tzinfo=None)
        return d
    except Exception:
        return None


def build_chat_eml(contact, msgs, base_dir, username):
    sorted_msgs = sorted(msgs, key=lambda m: (_sort_key(m) is None, _sort_key(m) or 0))
    safe_contact = safe_filename(contact, 40)
    filename = build_unique_path(os.path.join(base_dir, f"{safe_contact}.eml"))
    digest = MIMEMultipart('mixed')
    digest['Subject'] = f"Переписка с {contact}"
    digest['From'] = contact
    digest['To'] = username
    html_body = f"<html><body><h2>Переписка с: {html.escape(contact)}</h2><hr>"
    for m in sorted_msgs:
        html_body += "<div style='border:1px solid #ccc; padding:10px; margin-bottom:15px;'>"
        html_body += (
            f"<b>От:</b> {html.escape(m['from'])}<br>"
            f"<b>Дата:</b> {html.escape(m['date'])}<br>"
            f"<b>Тема:</b> {html.escape(m['subject'])}<hr>"
        )
        body_text = m['body']
        if '<html' not in body_text.lower():
            body_text = f"<pre>{html.escape(body_text)}</pre>"
        html_body += body_text
        if m['attachments']:
            html_body += "<br><b>Вложения:</b><ul>"
            for name, _ in m['attachments']:
                html_body += (
                    f'<li data-attachment="{html.escape(name, quote=True)}">'
                    f'{html.escape(name)}</li>'
                )
            html_body += "</ul>"
        html_body += "</div>"
    html_body += "</body></html>"
    digest.attach(MIMEText(html_body, 'html', 'utf-8'))
    for m in sorted_msgs:
        for name, data in m['attachments']:
            try:
                if not data:
                    continue
                if name.lower().endswith(('.jpg', '.jpeg', '.png', '.gif')):
                    part = MIMEImage(data, Name=name)
                else:
                    part = MIMEApplication(data, Name=name)
                part.add_header('Content-Disposition', 'attachment', filename=name)
                digest.attach(part)
            except Exception:
                pass
    with open(filename, "wb") as f:
        f.write(digest.as_bytes())
    return filename


# *************************************************************************************************
# СОСТОЯНИЕ СИНХРОНИЗАЦИИ
# *************************************************************************************************
def load_state(state_file):
    if os.path.exists(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Не удалось прочитать state {state_file}: {e}")
    return {}


def save_state(state_file, state):
    try:
        os.makedirs(os.path.dirname(state_file), exist_ok=True)
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Не удалось сохранить state {state_file}: {e}")


def get_last_uid(state, folder_name, uidvalidity):
    key = str(folder_name)
    entry = state.get(key)
    if not entry:
        return 0
    if uidvalidity is not None and entry.get("uidvalidity") != uidvalidity:
        logger.info(f"UIDVALIDITY для '{key}' изменился — начинаем с нуля.")
        return 0
    return int(entry.get("last_uid", 0))


def set_last_uid(state, folder_name, last_uid, uidvalidity):
    state[str(folder_name)] = {"last_uid": int(last_uid), "uidvalidity": uidvalidity}


# *************************************************************************************************
# ЛОГИКА ОДНОГО АККАУНТА
# *************************************************************************************************
def connect_to_server(imap_server, username, password):
    logger.info(f"[{username}] Подключение к {imap_server}...")
    client = IMAPClient(imap_server, ssl=True, port=993, timeout=120)
    client.login(username, password)
    logger.info(f"[{username}] Вход выполнен.")
    return client


def process_account(imap_server, username, password, base_save_dir):
    logger.info("┌" + "─" * 58 + "┐")
    logger.info(f"│ АККАУНТ: {username:<49}│")
    logger.info(f"│ IMAP:    {imap_server:<49}│")
    logger.info(f"│ Архив:   {base_save_dir:<49}│")
    logger.info("└" + "─" * 58 + "┘")

    os.makedirs(base_save_dir, exist_ok=True)
    my_email = username.lower()
    threads = defaultdict(list)
    state_file = os.path.join(base_save_dir, "_sync_state.json")
    state = load_state(state_file)

    client = connect_to_server(imap_server, username, password)

    try:
        folders = client.list_folders()
        for flags, delimiter, folder_name in folders:
            if b'\\Noselect' in flags:
                continue
            folder_str = str(folder_name)
            if ('корзина' in folder_str.lower() or 'спам' in folder_str.lower()
                    or 'trash' in folder_str.lower() or 'junk' in folder_str.lower()):
                continue

            logger.info(f"[{username}] Сканирование папки: {folder_str}")

            try:
                select_info = client.select_folder(folder_name, readonly=True)
                uidvalidity = select_info.get(b'UIDVALIDITY')
            except Exception as e:
                logger.warning(f"[{username}] Не удалось выбрать папку {folder_str}: {e}")
                continue

            last_uid = get_last_uid(state, folder_name, uidvalidity)

            try:
                msg_ids = client.search(['ALL'])
            except Exception as e:
                logger.warning(f"[{username}] Ошибка поиска в {folder_str}: {e}")
                continue

            if not msg_ids:
                continue

            new_uids = sorted(uid for uid in msg_ids if uid > last_uid)
            if not new_uids:
                logger.info(f"[{username}] [{folder_str}] новых писем нет (last_uid={last_uid})")
                continue

            total = len(new_uids)
            logger.info(f"[{username}] [{folder_str}] новых писем: {total} (last_uid={last_uid})")
            current_last_uid = last_uid

            for idx, msg_id in enumerate(new_uids, 1):
                retry_count = 0
                success = False
                while retry_count < 3 and not success:
                    try:
                        response = client.fetch([msg_id], ['RFC822'])
                        if msg_id not in response:
                            current_last_uid = max(current_last_uid, msg_id)
                            break
                        raw_email = response[msg_id][b'RFC822']
                        msg = email.message_from_bytes(raw_email)
                        subject = safe_decode_header(msg.get("Subject", ""))
                        from_raw = msg.get('From', '')
                        to_raw = msg.get('To', '')
                        contact, from_addr, to_addr = resolve_contact(msg, my_email)
                        contact = make_unique_unknown_contact(msg, contact)
                        body_text, attachments = get_attachments_and_body(msg)
                        threads[contact].append({
                            'date': msg.get('Date', ''),
                            'from': safe_decode_header(from_raw),
                            'to': safe_decode_header(to_raw),
                            'subject': subject,
                            'body': body_text,
                            'attachments': attachments
                        })
                        current_last_uid = max(current_last_uid, msg_id)
                        success = True
                    except Exception as e:
                        if is_connection_error(e):
                            logger.warning(f"[{username}] Соединение разорвано на письме {idx} ({folder_str}): {e}")
                            try:
                                client.logout()
                            except Exception:
                                pass
                            time.sleep(5)
                            reconnect_success = False
                            for attempt in range(3):
                                try:
                                    client = connect_to_server(imap_server, username, password)
                                    select_info = client.select_folder(folder_name, readonly=True)
                                    uidvalidity = select_info.get(b'UIDVALIDITY')
                                    reconnect_success = True
                                    logger.info(f"[{username}] Переподключение успешно.")
                                    break
                                except Exception as re_err:
                                    logger.warning(f"[{username}] Попытка {attempt+1} не удалась: {re_err}")
                                    time.sleep(3)
                            if not reconnect_success:
                                logger.error(f"[{username}] Не удалось переподключиться. Пропускаем папку {folder_str}.")
                                break
                            retry_count += 1
                        else:
                            logger.error(f"[{username}] [{folder_str}] Письмо {idx} пропущено: {e}")
                            break

                set_last_uid(state, folder_name, current_last_uid, uidvalidity)
                save_state(state_file, state)

                time.sleep(PAUSE_SECONDS)
                if idx % 50 == 0 or idx == total:
                    pct = idx * 100 // total
                    logger.info(f"[{username}] [{folder_str}] обработано {idx}/{total} ({pct}%)")
    except Exception as e:
        logger.error(f"[{username}] Критическая ошибка при скачивании: {e}")
    finally:
        try:
            client.logout()
        except Exception:
            pass
        save_state(state_file, state)

    # ******* СОХРАНЕНИЕ *******
    logger.info(f"[{username}] Найдено контактов: {len(threads)}")
    saved_count = 0
    for contact, msgs in threads.items():
        try:
            filename = build_chat_eml(contact, msgs, base_save_dir, username)
            saved_count += 1
            logger.debug(f"[{username}] Сохранено: {os.path.basename(filename)} ({len(msgs)} писем)")
        except Exception as e:
            logger.error(f"[{username}] Ошибка при сохранении {contact}: {e}")

    logger.info("─" * 60)
    logger.info(f"ИТОГИ АККАУНТА: {username}")
    logger.info(f"Контактов обработано : {len(threads)}")
    logger.info(f"Файлов сохранено     : {saved_count}")
    logger.info(f"Папка архива         : {os.path.abspath(base_save_dir)}")
    logger.info("─" * 60)

    return {
        "username": username,
        "contacts": len(threads),
        "files": saved_count,
    }


# *************************************************************************************************
# ЧТЕНИЕ СПИСКА АККАУНТОВ
# *************************************************************************************************
def load_accounts():
    accounts_file = os.environ.get("ACCOUNTS_FILE", "/data/accounts.json")
    if os.path.exists(accounts_file):
        try:
            with open(accounts_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list) and data:
                logger.info(f"Загружено аккаунтов из {accounts_file}: {len(data)}")
                return data
            logger.warning(f"{accounts_file} пуст или не является списком — fallback на ENV.")
        except Exception as e:
            logger.error(f"Не удалось прочитать {accounts_file}: {e} — fallback на ENV.")

    default_server = os.environ.get("IMAP_SERVER", "")
    accounts = []
    i = 1
    while True:
        username = os.environ.get(f"ACCOUNT_{i}_USERNAME")
        if not username:
            break
        accounts.append({
            "imap_server": os.environ.get(f"ACCOUNT_{i}_IMAP_SERVER", default_server),
            "username": username,
            "password": os.environ.get(f"ACCOUNT_{i}_PASSWORD", ""),
            "base_save_dir": os.environ.get(
                f"ACCOUNT_{i}_BASE_SAVE_DIR",
                f"/data/archive/account{i}"
            ),
        })
        i += 1
    if accounts:
        logger.info(f"Загружено аккаунтов из ENV: {len(accounts)}")
    return accounts


# *************************************************************************************************
# MAIN
# *************************************************************************************************
if __name__ == "__main__":
    setup_logging(os.environ.get("LOG_DIR", "/data/archive"))

    accounts = load_accounts()
    if not accounts:
        logger.error("Не найдено ни одного аккаунта. Проверьте accounts.json или ACCOUNT_N_* в окружении.")
        raise SystemExit(1)

    logger.info(f"Найдено аккаунтов: {len(accounts)}")
    results = []
    failed = []

    for acc in accounts:
        try:
            res = process_account(**acc)
            results.append(res)
        except Exception as e:
            logger.exception(f"Аккаунт {acc.get('username', '?')} пропущен: {e}")
            failed.append(acc.get('username', '?'))

    total_saved = sum(r["files"] for r in results)
    total_contacts = sum(r["contacts"] for r in results)

    logger.info("")
    logger.info("=" * 62)
    logger.info("  ИТОГОВАЯ СВОДКА")
    logger.info("=" * 62)
    logger.info(f"  {'Аккаунт':<30}{'Контактов':>12}{'Файлов':>10}")
    logger.info("  " + "-" * 58)
    for r in results:
        logger.info(f"  {r['username']:<30}{r['contacts']:>12}{r['files']:>10}")
    logger.info("  " + "-" * 58)
    logger.info(f" {'ИТОГО':<30}{total_contacts:>12}{total_saved:>10}")
    logger.info("=" * 62)

    if failed:
        logger.error(f"Не удалось обработать: {', '.join(failed)}")