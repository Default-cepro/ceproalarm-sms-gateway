#!/usr/bin/env python3
"""freecom.py — despacho masivo de un comando libre a todos los dispositivos.

Herramienta informal (rama feature/freecom, nunca mergeada a main).
Envía un comando SMS a cada teléfono de un .xlsx vía la API local del
teléfono (SMS Gateway Android app en modo local server). Fire-and-forget:
no espera respuestas ni usa webhooks ni registra comandos pendientes.

NO usar mientras corre el servicio 24/7 (python -m src.main): el teléfono
solo soporta un emisor a la vez.
"""

import argparse
import sys
import time
import uuid
from pathlib import Path

import httpx
from loguru import logger

from src.core.config import settings, normalize_excel_path
from src.core.phones import normalize_phone, format_phone_for_local_api
from src.storage.excel import load_devices

# Pequeña pausa entre envíos para no saturar el teléfono.
SEND_DELAY_SECONDS = 0.4


def setup_logging():
    logger.remove()
    logger.configure(extra={"component": "freecom"})
    logger.add(
        sys.stdout,
        level="INFO",
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
            "<level>{level:<8}</level> | "
            "<cyan>{extra[component]:<12}</cyan> | "
            "{message}"
        ),
    )


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Envío masivo de un comando libre a todos los dispositivos de un .xlsx."
    )
    parser.add_argument(
        "--free",
        "--command",
        dest="free",
        required=True,
        help="Comando libre a enviar (p.ej. STATUS#).",
    )
    parser.add_argument(
        "--path",
        dest="path",
        default=None,
        help="Ruta al .xlsx. Si se omite, usa EXCEL_PATH del entorno/.env.",
    )
    return parser.parse_args(argv)


def resolve_path(args) -> str:
    if args.path:
        resolved = normalize_excel_path(args.path)
    else:
        resolved = settings.excel_paths[0] if settings.excel_paths else ""

    if not resolved:
        logger.error("No se indicó --path y EXCEL_PATH está vacío en el entorno/.env.")
        sys.exit(1)
    if not Path(resolved).is_file():
        logger.error("El archivo .xlsx no existe: {}", resolved)
        sys.exit(1)
    return resolved


def main(argv=None) -> int:
    setup_logging()
    args = parse_args(argv)

    if not args.free or not args.free.strip():
        logger.error("--free no puede estar vacío.")
        return 1

    if not settings.local_api_enabled:
        logger.error(
            "SMS_GATE_LOCAL_API_ENABLED no está en 1. freecom solo usa la API local del teléfono."
        )
        return 1

    path = resolve_path(args)
    command = args.free.strip()

    try:
        df = load_devices(path, commands_config=None)
    except Exception as exc:
        logger.error("No se pudo leer el .xlsx ({}): {}", path, exc)
        return 1

    base_url = settings.local_api_base_url.rstrip("/")
    auth = httpx.BasicAuth(
        username=settings.local_api_username,
        password=settings.local_api_password,
    )

    sent = 0
    failed = 0
    skipped = 0
    total = 0

    with httpx.Client(timeout=30.0, trust_env=False) as client:
        for _, row in df.iterrows():
            total += 1
            raw_phone = row.get("Telefono", "")

            digits = normalize_phone(raw_phone)
            if not digits:
                skipped += 1
                logger.warning("Teléfono inválido/vacío; se omite: {!r}", raw_phone)
                continue

            api_phone = format_phone_for_local_api(raw_phone)
            if not api_phone:
                skipped += 1
                logger.warning("Teléfono no formateable; se omite: {!r}", raw_phone)
                continue

            message_id = str(uuid.uuid4())[:8]
            payload = {
                "id": message_id,
                "phoneNumbers": [api_phone],
                "message": command,
                "meta": {"freecom": True},
            }

            try:
                res = client.post(f"{base_url}/message", auth=auth, json=payload)
                if res.status_code < 400:
                    sent += 1
                    logger.info("Enviado {} -> HTTP {} OK", api_phone, res.status_code)
                else:
                    failed += 1
                    logger.error(
                        "Fallo {} -> HTTP {}: {}", api_phone, res.status_code, res.text[:200]
                    )
            except Exception as exc:
                failed += 1
                logger.error("Error al enviar {}: {}", api_phone, exc)

            time.sleep(SEND_DELAY_SECONDS)

    logger.info(
        "Resumen freecom: enviados={} fallidos={} omitidos={} total={}",
        sent,
        failed,
        skipped,
        total,
    )

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
