# -*- coding: utf-8 -*-
"""Сайт-визитка: живые показания USB CO2-монитора (Holtek USB-zyTemp, 04d9:a052).

Читает HID-отчёты напрямую, без сторонних сервисов. Поддерживает несколько
однотипных датчиков одновременно: при подключении нового он появляется на
странице автоматически.

Запуск:  python -m uvicorn server:app --host 127.0.0.1 --port 8100
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import hid
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from SINSIG import SigmaClient

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

VENDOR_ID = 0x04D9
PRODUCT_ID = 0xA052
MAGIC_TABLE = (0, 0, 0, 0, 0, 0, 0, 0)
# ключ расшифровки для оригинальных TFA AirCO2ntrol
MAGIC_WORD = [((w << 4) & 0xFF) | (w >> 4) for w in bytearray(b"Htemp99e")]

HISTORY_SECONDS = 72 * 60 * 60
MAX_POINTS = HISTORY_SECONDS + 60
DEVICE_RETENTION_SECONDS = 72 * 60 * 60
STALE_AFTER = 20.0        # секунд без пакетов -> датчик считается потерянным
SCAN_EVERY = 4.0          # период поиска новых датчиков
REMOTE_STALE_AFTER = 20.0
REMOTE_VALUE_STALE_AFTER = 10 * 60.0
SIGMA_CO2_THRESHOLD = 1400
SIGMA_PERIODIC_INTERVAL_SECONDS = 60
SIGMA_LOG_PATH = BASE_DIR / "sigma_events.log"

# Конфигурация имеет значения по умолчанию, чтобы интеграция работала и при
# запуске через systemd/uvicorn без предварительного `source SINSIG/env.sh`.
os.environ.setdefault("EVENTS_API", "http://84.237.50.138:8967/api/v1")
os.environ.setdefault("SIGMA_NO_AUTH", "1")
os.environ.setdefault("SOURCE_ID", "82a369a0-476d-4868-b3d1-997238f08711")

CODE_CO2 = 0x50
CODE_TEMP = 0x42
END_MESSAGE = 0x0D


# --------------------------------------------------------------------------
# протокол
# --------------------------------------------------------------------------
def _to_int(data: list[int]) -> int:
    value = 0
    for i, byte in enumerate(reversed(data)):
        value |= byte << (i * 8)
    return value


def _to_bytes(value: int) -> list[int]:
    return [(value >> (8 * i)) & 0xFF for i in range(7, -1, -1)]


def decrypt(message: list[int]) -> list[int]:
    """Расшифровка пакета оригинальных TFA AirCO2ntrol."""
    if len(message) != 8:
        return message
    shuffled = [message[i] for i in (2, 4, 0, 7, 1, 6, 5, 3)]
    value = _to_int(shuffled)
    value = (value >> 3) | ((value << 61) & 0xFFFFFFFFFFFFFFFF)
    return [(b - mw) & 0xFF for b, mw in zip(_to_bytes(value), MAGIC_WORD)]


def decode(message: list[int]) -> tuple[int | None, float | None]:
    """Разбор пакета: (CO2 ppm, температура °C). Оба значения опциональны."""
    if len(message) < 8:
        return None, None
    # хвост пакета: 0x0D и три нуля, затем контрольная сумма
    if message[4] != END_MESSAGE or message[5] or message[6] or message[7]:
        return None, None
    if (sum(message[:3]) & 0xFF) != message[3]:
        return None, None

    value = (message[1] << 8) | message[2]
    if message[0] == CODE_CO2:
        return int(value), None
    if message[0] == CODE_TEMP:
        return None, value * 0.0625 - 273.15
    return None, None


def classify(co2: int | None) -> tuple[str, str]:
    """Возвращает (код, подпись) для шкалы качества."""
    if co2 is None:
        return "unknown", "нет данных"
    if co2 < 600:
        return "excellent", "отлично"
    if co2 < 800:
        return "good", "хорошо"
    if co2 < 1000:
        return "moderate", "приемлемо"
    if co2 < 1400:
        return "poor", "душно"
    return "bad", "плохо"


# --------------------------------------------------------------------------
# один датчик
# --------------------------------------------------------------------------
class HistoryStore:
    """Небольшое постоянное хранилище последних 24 часов измерений."""

    def __init__(self, path: Path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS readings ("
            "sensor_id TEXT NOT NULL, timestamp REAL NOT NULL, "
            "co2 INTEGER, temp REAL)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS readings_sensor_time "
            "ON readings(sensor_id, timestamp)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS sensor_names ("
            "sensor_id TEXT PRIMARY KEY, name TEXT NOT NULL)"
        )
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS sensor_locations ("
            "sensor_id TEXT PRIMARY KEY, floor INTEGER NOT NULL, "
            "room TEXT NOT NULL DEFAULT '', x REAL, y REAL)"
        )
        location_columns = {row[1] for row in self.db.execute("PRAGMA table_info(sensor_locations)")}
        if "building" not in location_columns:
            self.db.execute(
                "ALTER TABLE sensor_locations ADD COLUMN building TEXT NOT NULL DEFAULT 'education'"
            )
        self.db.commit()
        self.prune()

    def prune(self, now: float | None = None) -> None:
        cutoff = (now or time.time()) - HISTORY_SECONDS
        with self.lock:
            self.db.execute("DELETE FROM readings WHERE timestamp < ?", (cutoff,))
            self.db.commit()

    def load(self, sensor_id: str, max_points: int | None = None) -> list[list[float | int | None]]:
        cutoff = time.time() - HISTORY_SECONDS
        with self.lock:
            rows = self.db.execute(
                "SELECT timestamp, co2, temp FROM readings "
                "WHERE sensor_id = ? AND timestamp >= ? ORDER BY timestamp",
                (sensor_id, cutoff),
            ).fetchall()
        if max_points and len(rows) > max_points:
            last = len(rows) - 1
            indices = {round(i * last / (max_points - 1)) for i in range(max_points)}
            rows = [row for index, row in enumerate(rows) if index in indices]
        return [[row[0], row[1], row[2]] for row in rows]

    def load_prefix(self, prefix: str) -> list[list[float | int | None]]:
        cutoff = time.time() - HISTORY_SECONDS
        with self.lock:
            rows = self.db.execute(
                "SELECT timestamp, co2, temp FROM readings "
                "WHERE sensor_id LIKE ? AND timestamp >= ? ORDER BY timestamp",
                (f"{prefix}%", cutoff),
            ).fetchall()
        return [[row[0], row[1], row[2]] for row in rows]

    def append(self, sensor_id: str, point: list) -> None:
        with self.lock:
            self.db.execute(
                "INSERT INTO readings(sensor_id, timestamp, co2, temp) VALUES (?, ?, ?, ?)",
                (sensor_id, point[0], point[1], point[2]),
            )
            self.db.execute(
                "DELETE FROM readings WHERE timestamp < ?",
                (time.time() - HISTORY_SECONDS,),
            )
            self.db.commit()

    def delete_sensor(self, sensor_id: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM readings WHERE sensor_id = ?", (sensor_id,))
            self.db.commit()

    def sensor_names(self) -> dict[str, str]:
        with self.lock:
            return dict(self.db.execute("SELECT sensor_id, name FROM sensor_names"))

    def sensor_ids(self) -> set[str]:
        with self.lock:
            reading_ids = self.db.execute(
                "SELECT DISTINCT sensor_id FROM readings"
            ).fetchall()
            named_ids = self.db.execute(
                "SELECT sensor_id FROM sensor_names"
            ).fetchall()
        return {row[0] for row in reading_ids + named_ids}

    def set_sensor_name(self, sensor_id: str, name: str | None) -> None:
        with self.lock:
            if name is None:
                self.db.execute("DELETE FROM sensor_names WHERE sensor_id = ?", (sensor_id,))
            else:
                self.db.execute(
                    "INSERT INTO sensor_names(sensor_id, name) VALUES (?, ?) "
                    "ON CONFLICT(sensor_id) DO UPDATE SET name = excluded.name",
                    (sensor_id, name),
                )
            self.db.commit()

    def sensor_locations(self) -> dict[str, dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT sensor_id, floor, room, x, y, building FROM sensor_locations"
            ).fetchall()
        return {
            row[0]: {"floor": row[1], "room": row[2], "x": row[3], "y": row[4],
                     "building": row[5]}
            for row in rows
        }

    def set_sensor_location(self, sensor_id: str, floor: int, room: str,
                            x: float | None, y: float | None,
                            building: str = "education") -> None:
        with self.lock:
            self.db.execute(
                "INSERT INTO sensor_locations(sensor_id, floor, room, x, y, building) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(sensor_id) DO UPDATE SET floor=excluded.floor, "
                "room=excluded.room, x=excluded.x, y=excluded.y, building=excluded.building",
                (sensor_id, floor, room, x, y, building),
            )
            self.db.commit()

    def delete_sensor_location(self, sensor_id: str) -> None:
        with self.lock:
            self.db.execute("DELETE FROM sensor_locations WHERE sensor_id = ?", (sensor_id,))
            self.db.commit()

    def merge_remote_streams(self, sensor_id: str) -> None:
        """Перенести историю и настройки старых потоков в базовый ID."""
        base_id = f"remote:{sensor_id}"
        prefix = f"{base_id}#t%"
        with self.lock:
            rows = self.db.execute(
                "SELECT sensor_id, timestamp, co2, temp FROM readings "
                "WHERE sensor_id LIKE ?", (prefix,),
            ).fetchall()
            if rows:
                self.db.executemany(
                    "INSERT INTO readings(sensor_id, timestamp, co2, temp) "
                    "VALUES (?, ?, ?, ?)",
                    [(f"remote:{sensor_id}", row[1], row[2], row[3]) for row in rows],
                )
                self.db.execute("DELETE FROM readings WHERE sensor_id LIKE ?", (prefix,))
            names = self.db.execute(
                "SELECT name FROM sensor_names WHERE sensor_id LIKE ? ORDER BY sensor_id", (prefix,)
            ).fetchall()
            if names and not self.db.execute(
                "SELECT 1 FROM sensor_names WHERE sensor_id = ?", (base_id,)
            ).fetchone():
                custom_name = next((row[0] for row in names if not row[0].startswith("CO₂ датчик ")), names[0][0])
                self.db.execute(
                    "INSERT INTO sensor_names(sensor_id, name) VALUES (?, ?)", (base_id, custom_name)
                )
            self.db.execute("DELETE FROM sensor_names WHERE sensor_id LIKE ?", (prefix,))
            locations = self.db.execute(
                "SELECT floor, room, x, y FROM sensor_locations WHERE sensor_id LIKE ? ORDER BY sensor_id",
                (prefix,),
            ).fetchall()
            if locations and not self.db.execute(
                "SELECT 1 FROM sensor_locations WHERE sensor_id = ?", (base_id,)
            ).fetchone():
                self.db.execute(
                    "INSERT INTO sensor_locations(sensor_id, floor, room, x, y) VALUES (?, ?, ?, ?, ?)",
                    (base_id, *locations[0]),
                )
            self.db.execute("DELETE FROM sensor_locations WHERE sensor_id LIKE ?", (prefix,))
            self.db.commit()


history_store = HistoryStore(BASE_DIR / "readings.sqlite3")


class SigmaReporter:
    """Отправляет показания и события превышения в SIGMA в фоне."""

    def __init__(self) -> None:
        self.client = SigmaClient()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sigma")
        self.lock = threading.Lock()
        self.above_threshold: set[str] = set()
        self.forecast_sent: set[str] = set()
        self.test_forecast_sent: set[str] = set()
        self.log_lock = threading.Lock()

    def _log_event(self, status: str, description: str, payload: dict,
                   measured_at: float | None, error: str | None = None) -> None:
        """Append a safe delivery record without storing credentials or tokens."""
        record = {
            "logged_at": datetime.now(timezone.utc).isoformat(),
            "status": status,
            "description": description,
            "measured_at": self._timestamp(measured_at).isoformat(),
            "event_type": payload.get("event_type", "sensor_reading"),
            "sensor_id": payload.get("sensor_id"),
            "sensor_name": payload.get("sensor_name"),
            "co2": payload.get("co2"),
            "temperature": payload.get("temperature"),
            "message": payload.get("message"),
            "test": payload.get("test", False),
        }
        if error:
            record["error"] = error
        line = json.dumps(record, ensure_ascii=False) + "\n"
        try:
            with self.log_lock:
                with SIGMA_LOG_PATH.open("a", encoding="utf-8") as log_file:
                    log_file.write(line)
        except OSError as exc:
            print(f"SIGMA: could not write event log: {exc}", flush=True)

    @staticmethod
    def _timestamp(timestamp: float | None) -> datetime:
        return datetime.fromtimestamp(timestamp or time.time(), timezone.utc)

    @staticmethod
    def _payload(sensor_id: str, sensor_name: str, co2: int,
                 temperature: float | None, measured_at: float | None,
                 location: dict | None = None) -> dict:
        return {
            "sensor_id": sensor_id,
            "sensor_name": sensor_name,
            "co2": co2,
            "temperature": temperature,
            "measured_at": SigmaReporter._timestamp(measured_at).isoformat(),
            "location": location,
        }

    def submit_reading(self, sensor_id: str, sensor_name: str, co2: int | None,
                       temperature: float | None, measured_at: float | None,
                       alert: bool = True, location: dict | None = None) -> None:
        if co2 is None:
            return
        with self.lock:
            was_above = sensor_id in self.above_threshold
            is_above = co2 > SIGMA_CO2_THRESHOLD
            if is_above:
                self.above_threshold.add(sensor_id)
            else:
                self.above_threshold.discard(sensor_id)
        if alert and is_above and not was_above:
            custom_name = history_store.sensor_names().get(sensor_id, sensor_name)
            location = history_store.sensor_locations().get(sensor_id, location)
            payload = self._payload(sensor_id, custom_name, co2, temperature, measured_at, location)
            payload.update({
                "event_type": "co2_threshold_exceeded",
                "severity": "warning",
                "threshold": SIGMA_CO2_THRESHOLD,
                "unit": "ppm",
                "message": f"{custom_name}: CO₂ {co2} ppm превышает порог {SIGMA_CO2_THRESHOLD} ppm. Проветрите помещение.",
            })
            self.executor.submit(
                self._send, f"Превышение CO₂ выше {SIGMA_CO2_THRESHOLD} ppm", payload, measured_at
            )

    def _send(self, description: str, payload: dict,
              measured_at: float | None) -> bool:
        try:
            self.client.send_event(description, payload, self._timestamp(measured_at))
            self._log_event("sent", description, payload, measured_at)
            return True
        except Exception as exc:
            self._log_event("failed", description, payload, measured_at, str(exc))
            print(f"SIGMA: не удалось отправить событие: {exc}", flush=True)
            return False

    def send_current(self, readings: list[dict]) -> list[dict]:
        futures = []
        submitted = []
        for reading in readings:
            if reading["co2"] is None:
                continue
            payload = self._payload(
                reading["sensor_id"], reading["sensor_name"], reading["co2"],
                reading["temperature"], reading["measured_at"], reading.get("location"),
            )
            futures.append(self.executor.submit(
                self._send, "Текущее значение CO₂ по запросу", payload,
                reading["measured_at"],
            ))
            submitted.append(payload)
        for future in futures:
            future.result()
        return submitted

    def submit_periodic(self, readings: list[dict]) -> None:
        for reading in readings:
            if reading["co2"] is None:
                continue
            payload = self._payload(
                reading["sensor_id"], reading["sensor_name"], reading["co2"],
                reading["temperature"], reading["measured_at"], reading.get("location"),
            )
            self.executor.submit(
                self._send, "Показание датчика CO₂", payload, reading["measured_at"]
            )

    def submit_forecast_events(self, events: list[dict]) -> None:
        """Отправить новые прогнозы один раз до исчезновения прогноза."""
        active_ids = {event["id"] for event in events}
        with self.lock:
            self.forecast_sent.intersection_update(active_ids)
            new_events = [event for event in events if event["id"] not in self.forecast_sent]
            self.forecast_sent.update(active_ids)
        for event in new_events:
            payload = {
                "event_type": event["event_type"],
                "severity": event["severity"],
                "sensor_id": event["sensor_id"],
                "sensor_name": event["sensor_name"],
                "co2": event["co2"],
                "threshold": event["threshold"],
                "unit": event["unit"],
                "growth_ppm_per_minute": event["growth_ppm_per_minute"],
                "minutes_to_threshold": event["minutes_to_threshold"],
                "predicted_at": self._timestamp(event["predicted_at"]).isoformat(),
                "measured_at": self._timestamp(event["measured_at"]).isoformat(),
                "trend_fit": event["trend_fit"],
                "schedule": event["schedule"],
                "location": event.get("location"),
                "message": event["message"],
            }
            self.executor.submit(
                self._send, "Прогнозируемое превышение CO₂", payload, event["measured_at"]
            )

    def submit_test_forecast_events(self, events: list[dict]) -> None:
        """Отправить тестовые прогнозы один раз до исчезновения прогноза."""
        active_ids = {event["id"] for event in events}
        with self.lock:
            self.test_forecast_sent.intersection_update(active_ids)
            new_events = [event for event in events if event["id"] not in self.test_forecast_sent]
            self.test_forecast_sent.update(active_ids)
        for event in new_events:
            payload = {
                "event_type": event["event_type"],
                "severity": event["severity"],
                "sensor_id": event["sensor_id"],
                "sensor_name": event["sensor_name"],
                "co2": event["co2"],
                "threshold": event["threshold"],
                "unit": event["unit"],
                "growth_ppm_per_minute": event["growth_ppm_per_minute"],
                "minutes_to_threshold": event["minutes_to_threshold"],
                "predicted_at": self._timestamp(event["predicted_at"]).isoformat(),
                "measured_at": self._timestamp(event["measured_at"]).isoformat(),
                "trend_fit": event["trend_fit"],
                "location": event.get("location"),
                "message": event["message"],
            }
            self.executor.submit(
                self._send, "Тестовый прогнозируемый рост CO₂", payload, event["measured_at"]
            )


sigma_reporter = SigmaReporter()


class Sensor:
    def __init__(self, info: dict):
        raw_path = info.get("path", b"")
        self.id = raw_path.decode("utf-8", "replace") if isinstance(raw_path, bytes) else str(raw_path)
        device_tag = hashlib.sha256(self.id.encode()).hexdigest()[:6].upper()
        self.info = {
            "name": f"CO₂ датчик {device_tag}",
            "manufacturer": info.get("manufacturer_string") or "—",
            "product": info.get("product_string") or "CO2 monitor",
            "serial": info.get("serial_number") or "—",
            "vid": f"{info.get('vendor_id', 0):04x}",
            "pid": f"{info.get('product_id', 0):04x}",
            "interface": info.get("interface_number", -1),
            "usage_page": info.get("usage_page", 0),
            "usage": info.get("usage", 0),
            "path": self.id,
        }

        self.lock = threading.Lock()
        self.history: deque = deque(history_store.load(self.id), maxlen=MAX_POINTS)
        self.co2: int | None = None
        self.temp: float | None = None
        self.discovered_at = time.time()
        self.last_update: float | None = None
        self.last_packet: str | None = None
        self.encoding: str | None = None
        self.packets = 0
        self.skipped = 0
        self.interval: float | None = None
        self._co2_times: deque = deque(maxlen=10)
        self._last_point = 0.0
        self.online = False
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- чтение ------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f"co2-{self.info['product']}")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _open(self):
        device = hid.device()
        device.open_path(self.id.encode())
        try:
            device.send_feature_report(MAGIC_TABLE)
        except Exception:
            pass
        try:
            device.set_nonblocking(0)
        except Exception:
            pass
        return device

    def _run(self) -> None:
        device = None
        while not self._stop.is_set():
            if device is None:
                try:
                    device = self._open()
                    with self.lock:
                        self.online = True
                        self.error = None
                except Exception as exc:
                    with self.lock:
                        self.online = False
                        self.error = str(exc)
                    self._stop.wait(3.0)
                    continue

            try:
                raw = device.read(8, 1000)
            except Exception as exc:
                with self.lock:
                    self.online = False
                    self.error = str(exc)
                try:
                    device.close()
                except Exception:
                    pass
                device = None
                self._stop.wait(2.0)
                continue

            if raw:
                self._handle([int(b) for b in raw])
            else:
                with self.lock:
                    if self.last_update and time.time() - self.last_update > STALE_AFTER:
                        self.online = False

        if device is not None:
            try:
                device.close()
            except Exception:
                pass

    def _handle(self, raw: list[int]) -> None:
        now = time.time()
        co2, temp = decode(raw)
        encoding = "plain"
        if co2 is None and temp is None:
            co2, temp = decode(decrypt(raw))
            if co2 is not None or temp is not None:
                encoding = "encrypted"

        with self.lock:
            self.packets += 1
            self.last_packet = " ".join(f"{b:02x}" for b in raw)
            if co2 is None and temp is None:
                self.skipped += 1
                return

            self.encoding = encoding
            self.online = True
            self.error = None
            self.last_update = now

            if co2 is not None:
                self.co2 = co2
                self._co2_times.append(now)
                if len(self._co2_times) >= 2:
                    deltas = [b - a for a, b in zip(self._co2_times, list(self._co2_times)[1:])]
                    deltas.sort()
                    self.interval = round(deltas[len(deltas) // 2], 2)
            if temp is not None:
                self.temp = temp

            if now - self._last_point >= 1.0:
                self._last_point = now
                point = [now, self.co2, self.temp]
                self.history.append(point)
                history_store.append(self.id, point)

            sigma_reporter.submit_reading(
                self.id, self.info["name"], self.co2, self.temp, now
            )

    # -- снимок для API ----------------------------------------------------
    def snapshot(self) -> dict:
        with self.lock:
            co2_values = [p[1] for p in self.history if p[1] is not None]
            temp_values = [p[2] for p in self.history if p[2] is not None]
            verdict_code, verdict = classify(self.co2)
            return {
                "id": self.id,
                "meta": self.info,
                "online": self.online,
                "error": self.error,
                "encoding": self.encoding,
                "co2": self.co2,
                "temp": None if self.temp is None else round(self.temp, 2),
                "verdict": verdict,
                "verdict_code": verdict_code,
                "last_update": self.last_update,
                "packets": self.packets,
                "skipped": self.skipped,
                "interval": self.interval,
                "last_packet": self.last_packet,
                "stats": {
                    "co2_min": min(co2_values) if co2_values else None,
                    "co2_max": max(co2_values) if co2_values else None,
                    "co2_avg": round(sum(co2_values) / len(co2_values)) if co2_values else None,
                    "samples": len(co2_values),
                    "temp_min": round(min(temp_values), 2) if temp_values else None,
                    "temp_max": round(max(temp_values), 2) if temp_values else None,
                },
                "history": [[round(p[0], 3), p[1], None if p[2] is None else round(p[2], 2)]
                            for p in list(self.history)[-600:]],
            }


# --------------------------------------------------------------------------
# поиск и обслуживание датчиков
# --------------------------------------------------------------------------
class SensorManager:
    def __init__(self) -> None:
        self.sensors: dict[str, Sensor] = {}
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._scan()
        self._thread = threading.Thread(target=self._run, daemon=True, name="co2-scan")
        self._thread.start()

    def _scan(self) -> None:
        try:
            found = hid.enumerate(VENDOR_ID, PRODUCT_ID)
        except Exception:
            found = []
        with self.lock:
            for info in found:
                raw_path = info.get("path", b"")
                key = raw_path.decode("utf-8", "replace") if isinstance(raw_path, bytes) else str(raw_path)
                if key not in self.sensors:
                    sensor = Sensor(info)
                    self.sensors[key] = sensor
                    sensor.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._scan()
            self._prune_inactive()
            self._stop.wait(SCAN_EVERY)

    def _prune_inactive(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self.lock:
            expired = []
            for sensor_id, sensor in self.sensors.items():
                with sensor.lock:
                    last_seen = sensor.last_update or sensor.discovered_at
                if now - last_seen > DEVICE_RETENTION_SECONDS:
                    sensor.stop()
                    expired.append(sensor_id)
            for sensor_id in expired:
                del self.sensors[sensor_id]
        for sensor_id in expired:
            history_store.delete_sensor(sensor_id)

    def stop(self) -> None:
        self._stop.set()
        with self.lock:
            for sensor in self.sensors.values():
                sensor.stop()

    def snapshot(self) -> dict:
        with self.lock:
            sensors = [s.snapshot() for s in self.sensors.values()]
        sensors.sort(key=lambda s: (not s["online"], s["meta"]["product"]))
        return {
            "time": time.time(),
            "count": len(sensors),
            "online": sum(1 for s in sensors if s["online"]),
            "sensors": sensors,
        }


class RemoteReading(BaseModel):
    sensor_id: str = Field(min_length=1, max_length=512)
    identity_version: int = Field(default=1, ge=1, le=2)
    legacy_sensor_id: str | None = Field(default=None, max_length=512)
    meta: dict = Field(default_factory=dict)
    co2: int | None = None
    temp: float | None = None
    encoding: str | None = None
    packets: int = 0
    skipped: int = 0
    interval: float | None = None
    last_packet: str | None = None
    sent_at: float | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)


class SensorRename(BaseModel):
    sensor_id: str = Field(min_length=1, max_length=512)
    name: str | None = Field(default=None, max_length=80)


class SensorLocation(BaseModel):
    sensor_id: str = Field(min_length=1, max_length=512)
    building: str = Field(default="education", pattern="^(education|kpa)$")
    floor: int = Field(ge=0, le=5)
    room: str = Field(default="", max_length=60)
    x: float | None = Field(default=None, ge=0, le=100)
    y: float | None = Field(default=None, ge=0, le=100)


class SigmaPeriodicSetting(BaseModel):
    enabled: bool


class SensorTestAlert(BaseModel):
    sensor_id: str = Field(min_length=1, max_length=512)
    action: str = Field(pattern="^(critical|forecast)$")


remote_readings: dict[str, dict] = {}
remote_lock = threading.Lock()


def split_metric_history(history: list, metric: str) -> list:
    index = 1 if metric == "co2" else 2
    return [[point[0], point[index], None] for point in history if point[index] is not None]


def remote_snapshot(item: dict, metric: str | None = None) -> dict:
    received_online = time.time() - item["received_at"] <= REMOTE_STALE_AFTER
    value_updated_at = item.get("value_updated_at", item["received_at"])
    value_online = time.time() - value_updated_at <= REMOTE_VALUE_STALE_AFTER
    online = received_online and value_online
    co2 = item["co2"] if metric != "temp" else None
    temp = item["temp"] if metric != "co2" else None
    verdict_code, verdict = classify(co2)
    sensor_id = item["sensor_id"]
    meta = item["meta"]
    history = item["history"]
    if metric:
        sensor_id = f"{sensor_id}:{metric}"
        meta = {
            **meta,
            "name": f"{meta.get('name', 'CO₂ датчик')} · {'CO₂' if metric == 'co2' else 'температура'}",
            "metric": metric,
        }
        history = split_metric_history(history, metric)
    return {
        "id": f"remote:{sensor_id}",
        "meta": meta,
        "online": online,
        "error": (None if online else
                  "показания не меняются" if received_online else
                  "удалённый агент не отвечает"),
        "encoding": item["encoding"], "co2": co2, "temp": temp,
        "verdict": verdict, "verdict_code": verdict_code,
        "last_update": item["sent_at"], "packets": item["packets"],
        "skipped": item["skipped"], "interval": item["interval"],
        "last_packet": item["last_packet"],
        "stats": {"co2_min": co2, "co2_max": co2, "co2_avg": co2,
                   "samples": 1 if co2 is not None else 0,
                   "temp_min": temp, "temp_max": temp},
        "history": history[-600:],
    }


def disambiguate_sensor_names(sensors: list[dict]) -> list[dict]:
    """Делает имена одинаковых датчиков различимыми только на сайте."""
    name_counts: dict[str, int] = {}
    for sensor in sensors:
        name = sensor["meta"].get("name") or "CO₂ датчик"
        name_counts[name] = name_counts.get(name, 0) + 1

    result = []
    for sensor in sensors:
        name = sensor["meta"].get("name") or "CO₂ датчик"
        if name_counts[name] > 1:
            suffix = sensor["id"].split(":")[-1][-6:].upper()
            meta = {**sensor["meta"], "name": f"{name} · {suffix}"}
            sensor = {**sensor, "meta": meta}
        result.append(sensor)
    return result


NSU_TIMEZONE = ZoneInfo("Asia/Novosibirsk")
# Расписание звонков https://table.nsu.ru/; каждый блок длится 45 минут.
NSU_LESSON_STARTS = ((9, 0), (10, 50), (12, 40), (14, 30), (16, 20), (18, 10), (20, 0))


def nsu_teaching_block(now: float) -> dict | None:
    """Текущий учебный блок; во время перерывов и в воскресенье — None."""
    local = datetime.fromtimestamp(now, NSU_TIMEZONE)
    if local.weekday() == 6:
        return None
    for number, (hour, minute) in enumerate(NSU_LESSON_STARTS, 1):
        start = local.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
        for part, offset in enumerate((0, 50 * 60), 1):
            block_start = start + offset
            block_end = block_start + 45 * 60
            if block_start <= now < block_end:
                return {"lesson": number, "part": part, "start": block_start, "end": block_end}
    return None


def forecast_co2_event(sensor: dict, now: float) -> dict | None:
    """Локальный прогноз роста в пределах текущего учебного блока НГУ."""
    block = nsu_teaching_block(now)
    if block is None:
        return None
    co2 = sensor.get("co2")
    if not sensor.get("online") or co2 is None or co2 >= SIGMA_CO2_THRESHOLD:
        return None
    points = sorted({
        point[0]: point[1] for point in sensor.get("history", [])
        if max(now - 300, block["start"]) <= point[0] <= now and point[1] is not None
    }.items())
    if len(points) < 10 or points[-1][0] - points[0][0] < 120 or now - points[-1][0] > 30:
        return None
    xs = [(timestamp - points[0][0]) / 60 for timestamp, _ in points]
    ys = [value for _, value in points]
    mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
    variance_x = sum((x - mean_x) ** 2 for x in xs)
    variance_y = sum((y - mean_y) ** 2 for y in ys)
    if not variance_x or not variance_y:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / variance_x
    residual = sum((y - (mean_y + slope * (x - mean_x))) ** 2 for x, y in zip(xs, ys))
    fit = max(0.0, 1 - residual / variance_y)
    if slope < 5 or fit < 0.8:
        return None
    minutes = (SIGMA_CO2_THRESHOLD - co2) / slope
    if not 0 < minutes <= 10 or now + minutes * 60 >= block["end"]:
        return None
    return {
        "id": f"co2_forecast:{sensor['id']}",
        "event_type": "co2_threshold_predicted",
        "severity": "warning",
        "sensor_id": sensor["id"],
        "sensor_name": sensor["meta"].get("name") or sensor["id"],
        "co2": co2,
        "threshold": SIGMA_CO2_THRESHOLD,
        "unit": "ppm",
        "growth_ppm_per_minute": round(slope, 1),
        "minutes_to_threshold": round(minutes, 1),
        "predicted_at": now + minutes * 60,
        "measured_at": points[-1][0],
        "trend_fit": round(fit, 3),
        "schedule": {
            "lesson": block["lesson"], "part": block["part"],
            "block_ends_at": block["end"], "timezone": "Asia/Novosibirsk",
            "source": "https://table.nsu.ru/",
        },
        "message": "Возможное превышение CO₂ до ближайшего перерыва. Рекомендуется проветрить помещение.",
    }


def forecast_co2_test_event(sensor: dict, now: float) -> dict | None:
    """Тестовый прогноз роста CO₂ без привязки к расписанию пар."""
    co2 = sensor.get("co2")
    if not sensor.get("online") or co2 is None or co2 >= SIGMA_CO2_THRESHOLD:
        return None
    points = sorted({
        point[0]: point[1] for point in sensor.get("history", [])
        if now - 300 <= point[0] <= now and point[1] is not None
    }.items())
    if len(points) < 10 or points[-1][0] - points[0][0] < 120 or now - points[-1][0] > 30:
        return None
    xs = [(timestamp - points[0][0]) / 60 for timestamp, _ in points]
    ys = [value for _, value in points]
    mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
    variance_x = sum((x - mean_x) ** 2 for x in xs)
    variance_y = sum((y - mean_y) ** 2 for y in ys)
    if not variance_x or not variance_y:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / variance_x
    residual = sum((y - (mean_y + slope * (x - mean_x))) ** 2 for x, y in zip(xs, ys))
    fit = max(0.0, 1 - residual / variance_y)
    if slope < 5 or fit < 0.8:
        return None
    minutes = (SIGMA_CO2_THRESHOLD - co2) / slope
    if not 0 < minutes <= 10:
        return None
    return {
        "id": f"co2_forecast_test:{sensor['id']}",
        "event_type": "co2_threshold_predicted_test",
        "severity": "warning",
        "sensor_id": sensor["id"],
        "sensor_name": sensor["meta"].get("name") or sensor["id"],
        "co2": co2,
        "threshold": SIGMA_CO2_THRESHOLD,
        "unit": "ppm",
        "growth_ppm_per_minute": round(slope, 1),
        "minutes_to_threshold": round(minutes, 1),
        "predicted_at": now + minutes * 60,
        "measured_at": points[-1][0],
        "trend_fit": round(fit, 3),
        "location": history_store.sensor_locations().get(sensor["id"]),
        "message": "Тестовый прогноз: CO₂ может превысить порог в ближайшие 10 минут.",
    }


manager = SensorManager()
manager.start()

app = FastAPI(title="CO2 live showcase", version="1.0.0")


@app.get("/api/state")
def api_state() -> dict:
    local = manager.snapshot()
    with remote_lock:
        now = time.time()
        normalized_remote = {}
        for item in remote_readings.values():
            base_id = item["sensor_id"].split("#t", 1)[0]
            previous = normalized_remote.get(base_id)
            if previous:
                latest = item if item["received_at"] >= previous["received_at"] else previous
                history = sorted(previous["history"] + item["history"], key=lambda point: point[0])
                normalized_remote[base_id] = {
                    **latest,
                    "sensor_id": base_id,
                    "meta": {**latest["meta"], "name": latest["meta"].get("name", "CO₂ датчик").split(" · поток", 1)[0]},
                    "history": history[-MAX_POINTS:],
                }
            else:
                normalized_remote[base_id] = {
                    **item,
                    "sensor_id": base_id,
                    "meta": {**item["meta"], "name": item["meta"].get("name", "CO₂ датчик").split(" · поток", 1)[0]},
                }
        remote_readings.clear()
        remote_readings.update(normalized_remote)
        expired = [sensor_id for sensor_id, item in remote_readings.items()
                   if now - item["received_at"] > DEVICE_RETENTION_SECONDS]
        for sensor_id in expired:
            del remote_readings[sensor_id]
        for sensor_id in expired:
            history_store.delete_sensor(f"remote:{sensor_id}")
        remote = []
        custom_names = history_store.sensor_names()
        for item in remote_readings.values():
            custom_name = custom_names.get(f"remote:{item['sensor_id']}")
            if custom_name:
                item = {**item, "meta": {**item["meta"], "name": custom_name}}
            remote.append(remote_snapshot(item))
    sensors = local["sensors"] + remote
    custom_names = history_store.sensor_names()
    for sensor in sensors:
        if sensor["id"] in custom_names and not (
            "3307" in sensor["meta"].get("name", "") and "#t" in sensor["id"]
        ):
            sensor["meta"] = {**sensor["meta"], "name": custom_names[sensor["id"]]}
    sensors = disambiguate_sensor_names(sensors)
    sensors.sort(key=lambda sensor: (not sensor["online"], sensor["meta"]["product"]))
    forecast_events = []
    test_forecast_events = []
    locations = history_store.sensor_locations()
    for sensor in sensors:
        event = forecast_co2_event(sensor, time.time())
        if event:
            event["location"] = locations.get(sensor["id"])
            forecast_events.append(event)
        test_event = forecast_co2_test_event(sensor, time.time())
        if test_event:
            test_forecast_events.append(test_event)
    sigma_reporter.submit_forecast_events(forecast_events)
    sigma_reporter.submit_test_forecast_events(test_forecast_events)
    return {
        "time": time.time(),
        "count": len(sensors),
        "online": sum(1 for sensor in sensors if sensor["online"]),
        "stream_count": len(remote) + len(local["sensors"]),
        "co2_threshold": SIGMA_CO2_THRESHOLD,
        "forecast_events": forecast_events,
        "test_forecast_events": test_forecast_events,
        "sensors": sensors,
    }


@app.get("/api/sensors")
def api_sensors() -> dict:
    """Возвращает ID датчиков, присутствующих сейчас или сохранённых в истории."""
    sensor_ids = history_store.sensor_ids()
    local = manager.snapshot()
    sensor_ids.update(sensor["id"] for sensor in local["sensors"])
    with remote_lock:
        sensor_ids.update(f"remote:{sensor_id}" for sensor_id in remote_readings)
    result = sorted(sensor_ids)
    return {"count": len(result), "sensor_ids": result}


@app.get("/api/sensor")
def api_sensor(sensor_id: str) -> dict:
    """Возвращает текущий снимок датчика по его ID."""
    snapshot = api_state()
    for sensor in snapshot["sensors"]:
        if sensor["id"] == sensor_id:
            return sensor
    raise HTTPException(status_code=404, detail="Датчик не найден")


@app.post("/api/sensors/name")
def rename_sensor(rename: SensorRename) -> dict:
    name = rename.name.strip() if rename.name is not None else None
    if name == "":
        name = None
    snapshot = api_state()
    if not any(sensor["id"] == rename.sensor_id for sensor in snapshot["sensors"]):
        raise HTTPException(status_code=404, detail="Датчик не найден")
    history_store.set_sensor_name(rename.sensor_id, name)
    return {"ok": True, "name": name}


@app.post("/api/sensors/test-alert")
def test_sensor_alert(test: SensorTestAlert) -> dict:
    snapshot = api_state()
    sensor = next((item for item in snapshot["sensors"] if item["id"] == test.sensor_id), None)
    if sensor is None:
        raise HTTPException(status_code=404, detail="Датчик не найден")

    now = time.time()
    sensor_name = sensor["meta"].get("name") or sensor["id"]
    location = history_store.sensor_locations().get(sensor["id"])
    if test.action == "critical":
        co2 = max(SIGMA_CO2_THRESHOLD + 100, sensor.get("co2") or 0)
        payload = sigma_reporter._payload(sensor["id"], sensor_name, co2, sensor.get("temp"), now, location)
        payload.update({
            "event_type": "co2_threshold_exceeded",
            "severity": "warning",
            "threshold": SIGMA_CO2_THRESHOLD,
            "unit": "ppm",
            "test": True,
            "message": f"Тест: {sensor_name}: CO₂ {co2} ppm превышает критический порог {SIGMA_CO2_THRESHOLD} ppm.",
        })
        sent = sigma_reporter.executor.submit(
            sigma_reporter._send, "Тестовое превышение критического уровня", payload, now,
        ).result()
        if not sent:
            raise HTTPException(status_code=502, detail="Не удалось отправить событие в Сигму; причина записана в истории событий")
        return {"ok": True, "message": "Тестовое превышение критического уровня отправлено"}

    co2 = min(SIGMA_CO2_THRESHOLD - 100, sensor.get("co2") or SIGMA_CO2_THRESHOLD - 300)
    event = {
        "event_type": "co2_threshold_predicted_test",
        "severity": "warning",
        "sensor_id": sensor["id"],
        "sensor_name": sensor_name,
        "co2": co2,
        "threshold": SIGMA_CO2_THRESHOLD,
        "unit": "ppm",
        "growth_ppm_per_minute": 20.0,
        "minutes_to_threshold": 5.0,
        "predicted_at": now + 300,
        "measured_at": now,
        "trend_fit": 0.99,
        "location": location,
        "message": "Тестовый прогноз: CO₂ может превысить критический порог в ближайшие 5 минут.",
    }
    payload = {
        key: event[key] for key in (
            "event_type", "severity", "sensor_id", "sensor_name", "co2", "threshold", "unit",
            "growth_ppm_per_minute", "minutes_to_threshold", "trend_fit", "location", "message",
        )
    }
    payload.update({
        "predicted_at": sigma_reporter._timestamp(event["predicted_at"]).isoformat(),
        "measured_at": sigma_reporter._timestamp(event["measured_at"]).isoformat(),
        "test": True,
    })
    sent = sigma_reporter.executor.submit(
        sigma_reporter._send, "Тестовое прогнозное превышение CO₂", payload, now,
    ).result()
    if not sent:
        raise HTTPException(status_code=502, detail="Не удалось отправить событие в Сигму; причина записана в истории событий")
    return {"ok": True, "message": "Тестовое прогнозное превышение отправлено"}


@app.get("/api/sensors/locations")
def sensor_locations() -> dict:
    return {"locations": history_store.sensor_locations()}


@app.put("/api/sensors/location")
def save_sensor_location(location: SensorLocation) -> dict:
    snapshot = api_state()
    if not any(sensor["id"] == location.sensor_id for sensor in snapshot["sensors"]):
        raise HTTPException(status_code=404, detail="Датчик не найден")
    history_store.set_sensor_location(
        location.sensor_id, location.floor, location.room.strip(), location.x, location.y,
        location.building,
    )
    return {"ok": True, "location": history_store.sensor_locations()[location.sensor_id]}


@app.delete("/api/sensors/location/{sensor_id:path}")
def delete_sensor_location(sensor_id: str) -> dict:
    history_store.delete_sensor_location(sensor_id)
    return {"ok": True}


@app.get("/api/history")
def api_history(sensor_id: str) -> dict:
    metric = None
    base_sensor_id = sensor_id
    if sensor_id.endswith(":co2"):
        metric = "co2"
        base_sensor_id = sensor_id[:-4]
    elif sensor_id.endswith(":temp"):
        metric = "temp"
        base_sensor_id = sensor_id[:-5]
    if metric and base_sensor_id.startswith("remote:"):
        history = split_metric_history(history_store.load(base_sensor_id), metric)
    elif base_sensor_id.startswith("remote:") and "#t" in base_sensor_id:
        base_id = base_sensor_id.split("#t", 1)[0]
        history = history_store.load(base_id, max_points=5400)
    elif base_sensor_id.startswith("remote:") and "#" in base_sensor_id:
        physical_id = base_sensor_id.rsplit("#", 1)[0]
        history = history_store.load_prefix(f"{physical_id}#")
    else:
        history = history_store.load(sensor_id, max_points=5400)
    return {
        "sensor_id": sensor_id,
        "history": history[-5400:],
    }


@app.post("/api/remote/reading")
def remote_reading(reading: RemoteReading) -> dict:
    if reading.identity_version == 2:
        number = reading.sensor_id.removeprefix("sensor-v2-")
        if (not reading.sensor_id.startswith("sensor-v2-") or len(number) != 64
                or any(char not in "0123456789abcdef" for char in number)):
            raise HTTPException(status_code=422, detail="Некорректный номер устройства v2")
    now = time.time()
    with remote_lock:
        expired = [sensor_id for sensor_id, item in remote_readings.items()
                   if now - item["received_at"] > DEVICE_RETENTION_SECONDS]
        for sensor_id in expired:
            del remote_readings[sensor_id]
        for sensor_id in expired:
            history_store.delete_sensor(f"remote:{sensor_id}")
        stream_id = reading.sensor_id
        history_store.merge_remote_streams(reading.sensor_id)
        history = history_store.load(f"remote:{stream_id}")
        item = remote_readings.get(stream_id)
        history = item["history"] if item else history_store.load(f"remote:{stream_id}")
        if item:
            history = item["history"]
        previous = item or {}
        if not item and history:
            previous = {"co2": history[-1][1], "temp": history[-1][2]}
        value_changed = (not history and not item) or (
            reading.co2 != previous.get("co2") or reading.temp != previous.get("temp")
        )
        value_updated_at = (
            now if value_changed else
            (item or {}).get("value_updated_at", history[-1][0] if history else now)
        )
        if (reading.co2 is not None and value_changed
                and (not history or now - history[-1][0] >= 1)):
            point = [reading.sent_at or now, reading.co2, reading.temp]
            history = (history + [point])[-MAX_POINTS:]
            history_store.append(f"remote:{stream_id}", point)
        remote_readings[stream_id] = {
            "sensor_id": stream_id,
            "meta": {**reading.meta,
                      "identity_version": reading.identity_version,
                      "name": reading.meta.get("name") or f"CO₂ датчик {stream_id[-6:].upper()}",
                     "remote": True,
                     "product": reading.meta.get("product") or "CO2 monitor (remote)",
                     "latitude": reading.latitude,
                     "longitude": reading.longitude},
            "co2": reading.co2, "temp": reading.temp,
            "encoding": reading.encoding, "packets": reading.packets,
            "skipped": reading.skipped, "interval": reading.interval,
            "last_packet": reading.last_packet, "sent_at": reading.sent_at or now,
            "received_at": now, "history": history,
            "value_updated_at": value_updated_at,
        }
        sigma_reporter.submit_reading(
            f"remote:{stream_id}",
            remote_readings[stream_id]["meta"]["name"],
            reading.co2,
            reading.temp,
            reading.sent_at or now,
        )
    return {"ok": True}


@app.get("/api/stream")
async def api_stream(request: Request) -> StreamingResponse:
    async def events():
        while True:
            if await request.is_disconnected():
                break
            payload = json.dumps(api_state(), ensure_ascii=False)
            yield f"data: {payload}\n\n"
            await asyncio.sleep(1.0)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store",
                                      "X-Accel-Buffering": "no"})


@app.get("/healthz")
def healthz() -> dict:
    snapshot = api_state()
    return {"ok": snapshot["online"] > 0, "sensors": snapshot["count"],
            "online": snapshot["online"]}


def current_sigma_readings(snapshot: dict) -> list[dict]:
    locations = history_store.sensor_locations()
    readings = []
    for sensor in snapshot["sensors"]:
        if not sensor["online"] or sensor["co2"] is None:
            continue
        readings.append({
            "sensor_id": sensor["id"],
            "sensor_name": sensor["meta"].get("name") or sensor["id"],
            "co2": sensor["co2"],
            "temperature": sensor["temp"],
            "measured_at": sensor["last_update"],
            "location": locations.get(sensor["id"]),
        })
    return readings


def sigma_periodic_loop() -> None:
    while True:
        if sigma_periodic_enabled.is_set():
            try:
                sigma_reporter.submit_periodic(current_sigma_readings(api_state()))
            except Exception as exc:
                print(f"SIGMA: не удалось сформировать периодическую отправку: {exc}", flush=True)
        time.sleep(SIGMA_PERIODIC_INTERVAL_SECONDS)


sigma_periodic_enabled = threading.Event()
sigma_periodic_enabled.set()
threading.Thread(target=sigma_periodic_loop, daemon=True, name="sigma-periodic").start()


@app.get("/api/sigma/periodic")
def sigma_periodic_status() -> dict:
    return {"enabled": sigma_periodic_enabled.is_set()}


@app.put("/api/sigma/periodic")
def set_sigma_periodic(setting: SigmaPeriodicSetting) -> dict:
    if setting.enabled:
        sigma_periodic_enabled.set()
    else:
        sigma_periodic_enabled.clear()
    return {"enabled": sigma_periodic_enabled.is_set()}


@app.post("/api/sigma/current")
def sigma_current() -> dict:
    """Отправить в SIGMA текущие значения всех доступных датчиков."""
    readings = current_sigma_readings(api_state())
    sent = sigma_reporter.send_current(readings)
    return {"ok": True, "count": len(sent), "readings": sent}


@app.get("/api/sigma/log")
def sigma_log(limit: int = 100) -> dict:
    """Return recent SIGMA delivery records for diagnostics."""
    limit = max(1, min(limit, 1000))
    if not SIGMA_LOG_PATH.exists():
        return {"events": []}
    try:
        lines = SIGMA_LOG_PATH.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Could not read SIGMA log: {exc}") from exc
    events = []
    for line in lines:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return {"events": events}


@app.get("/remote_agent.py")
def download_remote_agent() -> FileResponse:
    return FileResponse(BASE_DIR / "remote_agent.py", filename="remote_agent.py",
                        media_type="text/x-python")


@app.get("/remove_agent.ps1")
def download_agent_remover() -> FileResponse:
    return FileResponse(BASE_DIR / "remove_agent.ps1", filename="remove_agent.ps1",
                        media_type="application/octet-stream")


@app.get("/remove_agent.bat")
def download_agent_removal_launcher() -> FileResponse:
    return FileResponse(BASE_DIR / "remove_agent.bat", filename="remove_agent.bat",
                        media_type="application/octet-stream")


@app.get("/start_agent.bat")
def download_agent_launcher() -> FileResponse:
    return FileResponse(BASE_DIR / "start_agent.bat", filename="start_agent.bat",
                        media_type="application/octet-stream")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
