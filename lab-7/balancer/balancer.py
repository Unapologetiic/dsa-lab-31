"""Балансировщик нагрузки ЛР7: Round Robin + фоновый health check."""
import logging
import os
import threading
import time

import requests
from flask import Flask, Response, jsonify, request

PORT = int(os.environ.get("PORT", "8000"))
INSTANCES = os.environ.get(
    "INSTANCES", "localhost:5001,localhost:5002,localhost:5003"
)
CHECK_INTERVAL = 5     # секунд между проверками
CHECK_TIMEOUT = 1      # секунд на ответ /health
PROXY_TIMEOUT = 10

logging.basicConfig(level=logging.INFO, format="%(asctime)s [balancer] %(message)s")
log = logging.getLogger("balancer")

app = Flask(__name__)

pool = []          # общий список: {"host", "port", "alive"}
pool_lock = threading.Lock()
rr_counter = 0     # n — порядковый номер запроса

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
    "content-encoding", "content-length", "host",
}


def check_instance(host: str, port: int) -> bool:
    try:
        r = requests.get(f"http://{host}:{port}/health", timeout=CHECK_TIMEOUT)
        return r.status_code == 200
    except requests.RequestException:
        return False


def find(host: str, port: int):
    for inst in pool:
        if inst["host"] == host and inst["port"] == port:
            return inst
    return None


def health_loop():
    while True:
        with pool_lock:
            snapshot = list(pool)
        for inst in snapshot:
            alive = check_instance(inst["host"], inst["port"])
            with pool_lock:
                if inst["alive"] != alive:
                    log.info(
                        "%s:%s -> %s",
                        inst["host"], inst["port"],
                        "доступен (возвращён в пул)" if alive else "недоступен (исключён из пула)",
                    )
                inst["alive"] = alive
        time.sleep(CHECK_INTERVAL)


def pick_instance():
    """Round Robin: i = n mod k, k — размер активного пула."""
    global rr_counter
    with pool_lock:
        active = [i for i in pool if i["alive"]]
        if not active:
            return None
        inst = active[rr_counter % len(active)]
        rr_counter += 1
        return inst


# ---------- управление пулом ----------

@app.get("/instances")
def list_instances():
    with pool_lock:
        return jsonify([
            {
                "host": i["host"],
                "port": i["port"],
                "status": "доступен" if i["alive"] else "недоступен",
            }
            for i in pool
        ])


@app.post("/instances")
def add_instance():
    data = request.get_json(silent=True) or request.form
    host = data.get("host")
    try:
        port = int(data.get("port"))
    except (TypeError, ValueError):
        return jsonify(error="нужны параметры host и port (целое число)"), 400
    if not host:
        return jsonify(error="нужны параметры host и port"), 400
    alive = check_instance(host, port)
    with pool_lock:
        if find(host, port):
            return jsonify(error="экземпляр уже в пуле"), 409
        pool.append({"host": host, "port": port, "alive": alive})
    log.info("добавлен %s:%s (%s)", host, port, "доступен" if alive else "недоступен")
    return jsonify(host=host, port=port, alive=alive), 201


@app.delete("/instances/<addr>")
def delete_instance(addr):
    host, _, port = addr.rpartition(":")
    if not host or not port.isdigit():
        return jsonify(error="формат: <host>:<port>"), 400
    with pool_lock:
        inst = find(host, int(port))
        if inst is None:
            return jsonify(error="экземпляр не найден"), 404
        pool.remove(inst)
    log.info("удалён %s:%s", host, port)
    return jsonify(deleted=addr)


# ---------- проксирование всех остальных запросов ----------

@app.route("/", defaults={"path": ""}, methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@app.route("/<path:path>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def proxy(path):
    inst = pick_instance()
    if inst is None:
        return jsonify(error="нет доступных экземпляров"), 503
    target = f"http://{inst['host']}:{inst['port']}/{path}"
    headers = {k: v for k, v in request.headers if k.lower() not in HOP_BY_HOP}
    try:
        resp = requests.request(
            request.method, target,
            params=request.args, data=request.get_data(), headers=headers,
            timeout=PROXY_TIMEOUT, allow_redirects=False,
        )
    except requests.RequestException as exc:
        log.info("ошибка при обращении к %s:%s: %s", inst["host"], inst["port"], exc.__class__.__name__)
        return jsonify(error="экземпляр не отвечает", instance=f"{inst['host']}:{inst['port']}"), 502
    out_headers = [(k, v) for k, v in resp.headers.items() if k.lower() not in HOP_BY_HOP]
    out_headers.append(("X-Upstream", f"{inst['host']}:{inst['port']}"))
    log.info("%s /%s -> %s:%s (%s)", request.method, path, inst["host"], inst["port"], resp.status_code)
    return Response(resp.content, status=resp.status_code, headers=out_headers)


if __name__ == "__main__":
    for item in INSTANCES.split(","):
        item = item.strip()
        if item:
            h, _, p = item.rpartition(":")
            pool.append({"host": h, "port": int(p), "alive": False})
    # первая проверка сразу, дальше — каждые 5 секунд в фоне
    for inst in pool:
        inst["alive"] = check_instance(inst["host"], inst["port"])
    threading.Thread(target=health_loop, daemon=True).start()
    # debug=False: иначе перезагрузчик запустит два фоновых потока
    app.run(host="0.0.0.0", port=PORT, debug=False, threaded=True)
