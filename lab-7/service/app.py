"""Сервис ЛР7. Экземпляр настраивается переменными окружения:
INSTANCE_ID, PORT, STORAGE (memory | postgres), JOB_ENABLED (0 | 1), DATABASE_URL.
"""
import logging
import os
import random
import threading
import time

import psycopg2
from flask import Flask, jsonify

INSTANCE_ID = os.environ.get("INSTANCE_ID", "instance-1")
PORT = int(os.environ.get("PORT", "5001"))
STORAGE = os.environ.get("STORAGE", "memory")  # memory | postgres
JOB_ENABLED = os.environ.get("JOB_ENABLED", "0") == "1"
DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/lab7"
)

INIT_LOCK_KEY = 7000  # блокировка на время создания таблиц
JOB_KEY = 7001        # ключ задачи: одинаковый для всех экземпляров
JOB_INTERVAL = 10     # секунд
JOB_WORK_SECONDS = float(os.environ.get("JOB_WORK_SECONDS", "1"))  # имитация работы
JOB_JITTER = float(os.environ.get("JOB_JITTER", "3"))  # сдвиг таймеров экземпляров

logging.basicConfig(
    level=logging.INFO, format=f"%(asctime)s [{INSTANCE_ID}] %(message)s"
)
log = logging.getLogger("service")

app = Flask(__name__)

_memory_counter = 0
_memory_lock = threading.Lock()


def get_conn():
    return psycopg2.connect(DATABASE_URL)


def init_db():
    """Создаёт таблицы counters и job_runs (с повторами, пока БД не готова)."""
    for attempt in range(30):
        try:
            conn = get_conn()
            try:
                with conn, conn.cursor() as cur:
                    # три экземпляра стартуют одновременно: сериализуем создание таблиц
                    cur.execute("SELECT pg_advisory_xact_lock(%s)", (INIT_LOCK_KEY,))
                    cur.execute(
                        """CREATE TABLE IF NOT EXISTS counters (
                               name  text PRIMARY KEY,
                               value bigint NOT NULL DEFAULT 0)"""
                    )
                    cur.execute(
                        "INSERT INTO counters (name, value) VALUES ('visits', 0) "
                        "ON CONFLICT (name) DO NOTHING"
                    )
                    cur.execute(
                        """CREATE TABLE IF NOT EXISTS job_runs (
                               id          serial PRIMARY KEY,
                               slot        bigint NOT NULL UNIQUE,
                               instance_id text NOT NULL,
                               started_at  timestamptz NOT NULL DEFAULT now())"""
                    )
            finally:
                conn.close()
            log.info("БД инициализирована")
            return
        except psycopg2.OperationalError as exc:
            log.info("БД недоступна (попытка %s): %s", attempt + 1, str(exc).strip())
            time.sleep(2)
    raise RuntimeError("не удалось подключиться к PostgreSQL")


# ---------- счётчик посещений ----------

def increment_visits() -> int:
    global _memory_counter
    if STORAGE == "postgres":
        conn = get_conn()
        try:
            with conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE counters SET value = value + 1 "
                    "WHERE name = 'visits' RETURNING value"
                )
                return cur.fetchone()[0]
        finally:
            conn.close()
    with _memory_lock:
        _memory_counter += 1
        return _memory_counter


def get_visits() -> int:
    if STORAGE == "postgres":
        conn = get_conn()
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SELECT value FROM counters WHERE name = 'visits'")
                return cur.fetchone()[0]
        finally:
            conn.close()
    with _memory_lock:
        return _memory_counter


# ---------- эндпоинты ----------

@app.get("/health")
def health():
    return jsonify(status="ok", instance_id=INSTANCE_ID)


@app.get("/process")
def process():
    return jsonify(instance_id=INSTANCE_ID)


@app.post("/visits")
def visits_increment():
    return jsonify(visits=increment_visits(), instance_id=INSTANCE_ID)


@app.get("/visits")
def visits_get():
    return jsonify(visits=get_visits(), instance_id=INSTANCE_ID)


# ---------- периодическая задача ----------

def run_job_once():
    conn = get_conn()
    try:
        with conn, conn.cursor() as cur:  # одна транзакция
            cur.execute("SELECT pg_try_advisory_xact_lock(%s)", (JOB_KEY,))
            if not cur.fetchone()[0]:
                log.info("блокировка занята другим экземпляром, запуск пропущен")
                return
            slot = int(time.time()) // JOB_INTERVAL * JOB_INTERVAL
            cur.execute("SELECT 1 FROM job_runs WHERE slot = %s", (slot,))
            if cur.fetchone():
                log.info("slot %s: задача уже выполнена, запуск пропущен", slot)
                return
            log.info("slot %s: блокировка получена, выполняю задачу", slot)
            time.sleep(JOB_WORK_SECONDS)  # здесь полезная работа задачи
            cur.execute(
                "INSERT INTO job_runs (slot, instance_id) VALUES (%s, %s) "
                "ON CONFLICT (slot) DO NOTHING",
                (slot, INSTANCE_ID),
            )
            log.info("slot %s: задача выполнена и записана в job_runs", slot)
        # COMMIT при выходе из with -> блокировка снимается автоматически
    finally:
        conn.close()


def job_loop():
    """Просыпается раз в 10 секунд; у каждого экземпляра свой небольшой сдвиг."""
    while True:
        time.sleep(
            JOB_INTERVAL - time.time() % JOB_INTERVAL + random.uniform(0, JOB_JITTER)
        )
        try:
            run_job_once()
        except Exception:
            log.exception("ошибка фоновой задачи")


if __name__ == "__main__":
    if STORAGE == "postgres" or JOB_ENABLED:
        init_db()
    if JOB_ENABLED:
        threading.Thread(target=job_loop, daemon=True).start()
        log.info("фоновая задача включена")
    log.info("старт: STORAGE=%s, порт %s", STORAGE, PORT)
    app.run(host="0.0.0.0", port=PORT, debug=False, threaded=True)
