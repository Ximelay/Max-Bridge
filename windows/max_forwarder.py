# max_forwarder.py — запускать в Windows.
# Следит за базой уведомлений Windows и пересылает уведомления MAX на Mac.
#
#   python max_forwarder.py --list   показать приложения, от которых есть уведомления
#   python max_forwarder.py --recent последние 10 уведомлений с именем приложения
#   python max_forwarder.py --raw    последние 3 уведомления целиком, для отладки
#   python max_forwarder.py --test  отправить на Mac тестовое уведомление
#   python max_forwarder.py          обычная работа
#   MAX_Bridge.pyw                   запуск в системном трее
import json
import os
import sqlite3
import sys
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from threading import Event
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

DB = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db")
URL = "http://10.211.55.2:8765/"   # адрес Mac в сети Parallels
RECEIVER_FILE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MAX Bridge" / "receiver.txt"
TOKEN = "kmlB3AgeTZwGzI07xA8-G4IKKxtMcdWN"
# Уведомление пересылается, если строка из MATCH найдена в имени приложения
# или в подписи сайта, либо строка из MATCH_RAW — где угодно в уведомлении
# (браузеры часто прячут адрес сайта в служебных полях).
MATCH = ["max"]
MATCH_RAW = ["max.ru"]
SEND_TEXT = True     # False — на Mac будет только «Новое сообщение», без текста


def connect():
    return sqlite3.connect(f"{Path(DB).absolute().as_uri()}?mode=ro", uri=True)


def rows(after):
    con = connect()
    try:
        return con.execute(
            """SELECT n.Id, h.PrimaryId, n.Payload
               FROM Notification n JOIN NotificationHandler h ON h.RecordId = n.HandlerId
               WHERE n.Id > ? AND n.Type = 'toast' ORDER BY n.Id""",
            (after,),
        ).fetchall()
    finally:
        con.close()


def connection_settings_file():
    RECEIVER_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        with RECEIVER_FILE.open("x", encoding="utf-8") as settings:
            settings.write(f"{URL}\n")
    except FileExistsError:
        pass
    return RECEIVER_FILE


def receiver_url():
    try:
        address = RECEIVER_FILE.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return URL
    except (OSError, UnicodeError) as error:
        raise OSError(f"Не удалось прочитать адрес приёмника из файла {RECEIVER_FILE}.") from error

    try:
        endpoint = urlsplit(address)
        if (endpoint.scheme == "http" and endpoint.hostname and endpoint.port != 0
                and endpoint.username is None and endpoint.path in ("", "/")
                and not (endpoint.query or endpoint.fragment)
                and address.isascii()
                and all(char.isprintable() and not char.isspace() for char in address)):
            return address
    except ValueError:
        pass
    raise OSError("Укажите в файле настроек адрес приёмника в формате http://IPv4:8765/.")


def send(title, body):
    url = receiver_url()
    data = json.dumps({"title": title, "body": body}).encode()
    req = urllib.request.Request(
        url, data, {"X-Token": TOKEN, "Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=3):
            pass
    except OSError as error:
        raise ConnectionError(describe_send_error(error, url)) from error


def send_test():
    send("MAX", "Test: notifications from Windows work")


def describe_send_error(error, url):
    endpoint = urlsplit(url).netloc
    if isinstance(error, HTTPError):
        if error.code == 403:
            return (f"Приёмник на Mac ({endpoint}) отклонил запрос. "
                    "Проверьте, совпадает ли токен на Mac и в Windows.")
        return f"Приёмник на Mac ({endpoint}) вернул HTTP {error.code}."

    reason = error.reason if isinstance(error, URLError) else error
    if isinstance(reason, ConnectionRefusedError) or getattr(reason, "winerror", None) == 10061:
        return (f"Приёмник на Mac ({endpoint}) отклонил подключение. "
                "Откройте MAX Bridge на Mac и проверьте его статус в строке меню.")
    if isinstance(reason, TimeoutError):
        return (f"Приёмник на Mac ({endpoint}) не ответил вовремя. "
                "Проверьте, работает ли MAX Bridge и доступен ли указанный адрес из Windows.")
    return f"Не удалось отправить уведомление на Mac ({endpoint}).\n\n{reason}"


def parse(payload):
    """Возвращает (заголовок, текст, подпись сайта)."""
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8", "ignore")
    texts, source = [], ""
    try:
        for t in ET.fromstring(payload or "").iter("text"):
            if not t.text:
                continue
            if t.get("placement") == "attribution":
                source = t.text
            else:
                texts.append(t.text)
    except ET.ParseError:
        pass
    title = texts[0] if texts else "MAX"
    body = " ".join(texts[1:]) if SEND_TEXT else "Новое сообщение"
    return title, body, source


def raw_text(payload):
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8", "ignore")
    return payload or ""


def is_max(app, source, payload):
    where = f"{app or ''} {source}".lower()
    raw = raw_text(payload).lower()
    return any(m in where for m in MATCH) or any(m in raw for m in MATCH_RAW)


def watch(stop, report=None):
    last = None
    status = None
    delivery_failed = False
    while not stop.is_set():
        try:
            batch = rows(last if last is not None else 0)
        except sqlite3.Error:
            current = "База уведомлений недоступна"
        else:
            if last is None:
                # При запуске пропускаем уведомления, уже записанные в базу.
                last = batch[-1][0] if batch else 0
                batch = []
            for nid, app, payload in batch:
                if stop.is_set():
                    return
                last = nid
                title, body, source = parse(payload)
                if is_max(app, source, payload):
                    try:
                        send(title, body)
                    except OSError:
                        delivery_failed = True
                    else:
                        delivery_failed = False
            current = ("Последнее уведомление MAX не доставлено" if delivery_failed
                       else "Ожидает уведомлений MAX")
        if current != status:
            status = current
            if report is not None:
                report(status)
        stop.wait(2)


def main():
    if "--list" in sys.argv:
        con = connect()
        for (pid,) in con.execute("SELECT DISTINCT PrimaryId FROM NotificationHandler"):
            print(pid)
        con.close()
        return
    if "--recent" in sys.argv:
        recent = rows(0)[-10:]
        if not recent:
            print("В базе нет ни одного уведомления.")
        for nid, app, payload in recent:
            title, body, source = parse(payload)
            mark = "  <-- будет переслано" if is_max(app, source, payload) else ""
            print(f"{app}  [{source}]{mark}\n    {title} | {body[:60]}\n")
        return
    if "--raw" in sys.argv:
        for nid, app, payload in rows(0)[-3:]:
            print(f"=== {app}\n{raw_text(payload)}\n")
        return
    if "--test" in sys.argv:
        try:
            send_test()
        except OSError as error:
            print(error, file=sys.stderr)
            return 1
        print("Отправлено. Проверьте баннер на Mac.")
        return

    try:
        watch(Event())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
