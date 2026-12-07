"""Удалённый агент MONTORCO для компьютера с USB CO2-датчиком.

Запуск:
  python remote_agent.py --url https://eco.curxtor.ru/co2 \
      --sensor-path 'путь из --list'
"""
from __future__ import annotations

import argparse
import hashlib
import json
import threading
import time
import uuid
from urllib.request import Request, urlopen

import hid

VENDOR_ID = 0x04D9
PRODUCT_ID = 0xA052
MAGIC_TABLE = (0, 0, 0, 0, 0, 0, 0, 0)
MAGIC_WORD = [((w << 4) & 0xFF) | (w >> 4) for w in bytearray(b"Htemp99e")]


def host_identity() -> str:
    """MAC сетевой карты; случайный fallback uuid.getnode не принимается."""
    node = uuid.getnode()
    if node <= 0 or node >= (1 << 48) - 1 or node & (1 << 40):
        raise RuntimeError("Не удалось определить MAC-адрес сетевой карты компьютера")
    return "mac:" + ":".join(f"{byte:02x}" for byte in node.to_bytes(6, "big"))


def device_identity(info: dict, host_id: str) -> dict:
    """Не зависит от показаний; полный SHA-256 служит номером устройства."""
    path = info.get("path", b"")
    # Сохраняем точные байты пути: замена невалидного UTF-8 может склеить пути.
    path_key = path.hex() if isinstance(path, bytes) else str(path)
    serial = str(info.get("serial_number") or "").strip()
    if serial in ("0", "—", "unknown") or info.get("duplicate_serial"):
        serial = ""
    source = "usb-serial" if serial else "host-usb-path"
    if not serial and not path_key:
        raise ValueError("У устройства нет ни серийного номера, ни HID-пути")
    key = json.dumps([2, host_id, info.get("vendor_id", VENDOR_ID),
                      info.get("product_id", PRODUCT_ID), source, serial or path_key,
                      info.get("interface_number", -1), info.get("usage_page", 0),
                      info.get("usage", 0)], ensure_ascii=True, separators=(",", ":"))
    number = hashlib.sha256(key.encode()).hexdigest().upper()
    return {"sensor_id": f"sensor-v2-{number.lower()}",
            "device_number": number, "hardware_serial": serial or None,
            "host_identity_source": "mac-address",
            "identity_source": source, "identity_version": 2}


def _to_int(data: list[int]) -> int:
    value = 0
    for byte in data:
        value = (value << 8) | byte
    return value


def _to_bytes(value: int) -> list[int]:
    return [(value >> (8 * i)) & 0xFF for i in range(7, -1, -1)]


def decrypt(message: list[int]) -> list[int]:
    shuffled = [message[i] for i in (2, 4, 0, 7, 1, 6, 5, 3)]
    value = _to_int(shuffled)
    value = (value >> 3) | ((value << 61) & 0xFFFFFFFFFFFFFFFF)
    return [(b - mw) & 0xFF for b, mw in zip(_to_bytes(value), MAGIC_WORD)]


def decode(message: list[int]) -> tuple[int | None, float | None]:
    if len(message) < 8 or message[4:] != [0x0D, 0, 0, 0]:
        return None, None
    if (sum(message[:3]) & 0xFF) != message[3]:
        return None, None
    value = (message[1] << 8) | message[2]
    if message[0] == 0x50:
        return value, None
    if message[0] == 0x42:
        return None, value * 0.0625 - 273.15
    return None, None


def devices() -> list[dict]:
    return hid.enumerate(VENDOR_ID, PRODUCT_ID)


def send(url: str, payload: dict) -> None:
    request = Request(
        f"{url.rstrip('/')}/api/remote/reading",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=10) as response:
        if response.status != 200:
            raise RuntimeError(f"server returned HTTP {response.status}")


def run_device(args: argparse.Namespace, info: dict) -> None:
    path = info.get("path", b"")
    identity = device_identity(info, args.host_id)
    sensor_id = identity["sensor_id"]
    display_name = f"CO₂ датчик {identity['device_number'][:12]}"
    meta = {
        "name": display_name,
        "manufacturer": info.get("manufacturer_string"),
        "product": info.get("product_string") or "CO2 monitor",
        "serial": identity["device_number"],
        **{key: value for key, value in identity.items() if key != "sensor_id"},
        "vid": f"{info.get('vendor_id', VENDOR_ID):04x}",
        "pid": f"{info.get('product_id', PRODUCT_ID):04x}",
        "interface": info.get("interface_number", -1),
        "usage_page": info.get("usage_page", 0),
        "usage": info.get("usage", 0),
        "path": "remote agent",
        "latitude": args.latitude,
        "longitude": args.longitude,
    }
    co2 = None
    temp = None
    packets = 0
    skipped = 0
    last_packet = None
    last_co2_at = None
    interval = None
    encoding = None
    last_send = 0.0
    last_valid_reading = 0.0
    next_connect = 0.0
    device = None
    while True:
        if device is None:
            delay = next_connect - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            try:
                device = hid.device()
                device.open_path(path)
                try:
                    device.send_feature_report(MAGIC_TABLE)
                except Exception:
                    pass
                device.set_nonblocking(0)
                print(f"{display_name}: датчик подключён", flush=True)
            except Exception as exc:
                if device is not None:
                    try:
                        device.close()
                    except Exception:
                        pass
                device = None
                next_connect = time.monotonic() + 4.0
                print(f"{display_name}: датчик недоступен, повторю поиск: {exc}", flush=True)
                continue

        try:
            raw = device.read(8, 1000)
        except Exception as exc:
            try:
                device.close()
            except Exception:
                pass
            device = None
            next_connect = time.monotonic() + 2.0
            print(f"{display_name}: ошибка чтения, переподключаюсь: {exc}", flush=True)
            continue

        if raw:
            raw = [int(byte) for byte in raw]
            packets += 1
            last_packet = " ".join(f"{byte:02x}" for byte in raw)
            current_co2, current_temp = decode(raw)
            packet_encoding = "plain"
            if current_co2 is None and current_temp is None:
                current_co2, current_temp = decode(decrypt(raw)) if len(raw) == 8 else (None, None)
                packet_encoding = "encrypted"
            if current_co2 is None and current_temp is None:
                skipped += 1
            else:
                now = time.time()
                last_valid_reading = time.monotonic()
                encoding = packet_encoding
                if current_co2 is not None:
                    if last_co2_at is not None:
                        interval = round(now - last_co2_at, 2)
                    last_co2_at = now
                    co2 = current_co2
                if current_temp is not None:
                    temp = round(current_temp, 2)

        if last_valid_reading and time.monotonic() - last_valid_reading > 20.0:
            try:
                device.close()
            except Exception:
                pass
            device = None
            last_valid_reading = 0.0
            next_connect = time.monotonic() + 2.0
            print(f"{display_name}: показания не поступают, переподключаюсь", flush=True)
            continue

        if co2 is not None and time.monotonic() - last_send >= 1.0:
            try:
                send(args.url, {
                    "sensor_id": sensor_id,
                    "identity_version": 2,
                    "meta": meta,
                    "co2": co2,
                    "temp": temp,
                    "encoding": encoding,
                    "packets": packets,
                    "skipped": skipped,
                    "interval": interval,
                    "last_packet": last_packet,
                    "sent_at": time.time(),
                })
                last_send = time.monotonic()
                print(f"{display_name}: CO2={co2} ppm, temp={temp} C", flush=True)
            except Exception as exc:
                print(f"Сервер недоступен; повторю отправку: {exc}", flush=True)
                time.sleep(2)


def run(args: argparse.Namespace) -> None:
    args.host_id = host_identity()
    workers: dict[str, threading.Thread] = {}
    while True:
        try:
            found = devices()
        except Exception as exc:
            print(f"Не удалось выполнить поиск HID-устройств: {exc}", flush=True)
            time.sleep(4)
            continue

        serial_counts: dict[str, int] = {}
        for info in found:
            serial = str(info.get("serial_number") or "").strip()
            serial_counts[serial] = serial_counts.get(serial, 0) + 1
        found = [{**info, "duplicate_serial": serial_counts[str(info.get("serial_number") or "").strip()] > 1}
                 for info in found]
        selected = found
        if args.sensor_path:
            selected = [item for item in found
                        if args.sensor_path in str(item.get("path", ""))]

        if not selected:
            if args.sensor_path and found:
                print(f"Устройство с путём {args.sensor_path!r} не найдено; найдено HID устройств: {len(found)}",
                      flush=True)
            else:
                print("CO2-датчики VID 04d9 PID a052 не найдены; повторный поиск через 4 секунды...",
                      flush=True)
            time.sleep(4)
            continue

        for info in selected:
            path = info.get("path", b"")
            key = path.hex() if isinstance(path, bytes) else str(path)
            worker = workers.get(key)
            if worker is None or not worker.is_alive():
                product = info.get("product_string") or "CO2 monitor"
                vendor_id = info.get("vendor_id", VENDOR_ID)
                product_id = info.get("product_id", PRODUCT_ID)
                print(
                    f"Найдено устройство: {product}; VID:PID={vendor_id:04x}:{product_id:04x}; "
                    f"путь={key}; запускаю чтение",
                    flush=True,
                )
                worker = threading.Thread(target=run_device, args=(args, info), daemon=True)
                worker.start()
                workers[key] = worker
        time.sleep(4)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="https://eco.curxtor.ru/co2")
    parser.add_argument("--sensor-path", default="")
    parser.add_argument("--latitude", type=float)
    parser.add_argument("--longitude", type=float)
    parser.add_argument("--list", action="store_true", dest="list_devices")
    args = parser.parse_args()
    if args.list_devices:
        try:
            found = devices()
        except Exception as exc:
            raise SystemExit(f"Не удалось перечислить HID-устройства: {exc}") from exc
        host_id = host_identity()
        for item in found:
            serial = str(item.get("serial_number") or "").strip()
            item = {**item, "duplicate_serial": sum(
                str(other.get("serial_number") or "").strip() == serial for other in found) > 1}
            print(json.dumps({**item, **device_identity(item, host_id)}, ensure_ascii=False,
                             default=lambda value: value.decode(errors="replace")))
        return
    run(args)


if __name__ == "__main__":
    main()
