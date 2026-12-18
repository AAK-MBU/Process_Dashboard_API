"""TCP-lytter til Spiff Arenas event stream.

Spiff-backenden sender sine hændelser som JSON-linjer over TCP, når
``SPIFFWORKFLOW_BACKEND_EVENT_STREAM_HOST`` og ``_PORT`` peger på lytteren. Hver linje har
formen ``{"version", "type", "id", "source", "timestamp", "data"}``, hvor ``type`` er
``spiff.task`` (tilstandsskift på en task), ``spiff.workflow`` (workflowet afsluttet) eller
``spiff.event`` (fx ``process_instance_created``/``process_instance_completed``).

To leveringsformer understøttes på samme port:

- **Uden kvittering:** Spiff sender hændelserne direkte. Tabte hændelser sendes ikke igen.
- **Med kvittering** (``SPIFFWORKFLOW_BACKEND_EVENT_STREAM_ACK_ENABLED=true``): Spiff
  sender først linjen ``SPIFF-ANALYTICS/2`` og venter på ``READY``. Derefter kvitteres hver
  hændelse i modtagerækkefølge med ``ACK <id>``; en hændelse, der ikke kan læses, afvises
  med ``NACK <årsag>``, og Spiff dropper den. Ukvitterede hændelser sendes igen ved næste
  forbindelse.

Hver hændelse gemmes i databasen (``spiff_event``) og behandles, før den kvitteres
(``handler``, normalt ``app.services.spiff_sync.store_and_apply``): run, step og step-run
findes, og step-status sættes. Kan hændelsen ikke gemmes (fx fordi databasen er nede),
kvitteres den ikke; forbindelsen lukkes, og Spiff sender den igen. Hændelserne behandles
én ad gangen på tværs af forbindelser, så rækkefølgen pr. forbindelse holder.

Desuden lægges hver hændelse i en ringbuffer i hukommelsen, logges som én linje og kan
skrives til en JSONL-fil. Bufferen læses af ``GET /api/v1/admin/spiff-events``; den er pr.
proces og tømmes ved genstart. Lytteren forudsætter én uvicorn-worker. Forbindelser har
ingen godkendelse ud over ``SPIFF_EVENTS_ALLOWED_HOSTS`` og et eget Docker-netværk.
"""

import asyncio
import json
import logging
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("app.spiff_events")

ACK_PROTOCOL_LINE = b"SPIFF-ANALYTICS/2"
MAX_LINE_BYTES = 1024 * 1024

# Felter fra ``data``, der kopieres op i resuméet. Resten ligger i ``raw``.
SUMMARY_FIELDS = (
    "process_instance_id",
    "process_model_identifier",
    "task_spec",
    "task_type",
    "state",
    "message",
    "bpmn_name",
    "milestone",
    "completed",
    "success",
    "error_info",
    "username",
)


@dataclass
class ListenerStats:
    """Tællere for lytterens tilstand.

    Attributes:
        listening: Om TCP-serveren er bundet til porten.
        address: ``host:port``, serveren lytter på.
        connections_open: Antal åbne forbindelser fra Spiff.
        connections_total: Antal forbindelser siden start.
        connections_rejected: Forbindelser afvist af ``SPIFF_EVENTS_ALLOWED_HOSTS``.
        events_total: Antal læste hændelser siden start.
        events_rejected: Linjer, der ikke kunne læses som JSON.
        events_unstored: Hændelser, der ikke kunne gemmes og derfor ikke blev kvitteret.
        last_event_at: Unix-tid for seneste hændelse.
        last_error: Seneste fejltekst fra serveren.
    """

    listening: bool = False
    address: str | None = None
    connections_open: int = 0
    connections_total: int = 0
    connections_rejected: int = 0
    events_total: int = 0
    events_rejected: int = 0
    events_unstored: int = 0
    last_event_at: float | None = None
    last_error: str | None = None


@dataclass
class SpiffEventStore:
    """Ringbuffer med de senest modtagne hændelser.

    Skrives fra event-loopet og læses fra admin-endpointet i en anden tråd; ``lock``
    beskytter begge veje.

    Attributes:
        maxlen: Højeste antal hændelser i bufferen; ældste falder ud først.
        capture_file: JSONL-fil, hver modtaget hændelse tilføjes til, eller ``None``.
        stats: Lytterens tællere.
    """

    maxlen: int = 2000
    capture_file: Path | None = None
    stats: ListenerStats = field(default_factory=ListenerStats)
    _events: deque = field(init=False)
    _seq: int = field(default=0, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def __post_init__(self) -> None:
        self._events = deque(maxlen=self.maxlen)

    def add(self, event: dict[str, Any], peer: str) -> dict[str, Any]:
        """Gemmer en hændelse og returnerer den gemte post.

        Posten lægges i ringbufferen og tilføjes som én JSON-linje til ``capture_file``,
        når den er sat. Kan filen ikke skrives, logges en advarsel, og posten ligger kun i
        bufferen.

        Args:
            event: Hændelsen som Spiff sendte den. Læser ``id``, ``type``, ``timestamp``
                og ``data`` (se ``SUMMARY_FIELDS``); hele hændelsen gemmes i ``raw``.
            peer: Afsenderens adresse.

        Returns:
            Posten med ``seq`` (løbenummer i denne proces), ``received_at``, ``peer``,
            resuméfelterne og ``raw``.
        """
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        with self._lock:
            self._seq += 1
            entry: dict[str, Any] = {
                "seq": self._seq,
                "received_at": time.time(),
                "peer": peer,
                "id": event.get("id"),
                "type": event.get("type"),
                "timestamp": event.get("timestamp"),
            }
            for name in SUMMARY_FIELDS:
                if name in data:
                    entry[name] = data[name]
            entry["raw"] = event
            self._events.append(entry)
            self.stats.events_total += 1
            self.stats.last_event_at = entry["received_at"]
        if self.capture_file is not None:
            try:
                with self.capture_file.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
            except OSError as e:
                logger.warning("Could not write Spiff event to %s: %s", self.capture_file, e)
        return entry

    def query(
        self,
        process_instance_id: str | None = None,
        after_seq: int = 0,
        limit: int = 500,
        include_raw: bool = False,
    ) -> list[dict[str, Any]]:
        """Returnerer gemte hændelser, ældste først.

        Args:
            process_instance_id: Kun hændelser for denne Spiff-instans (sammenlignes som
                tekst, fordi Spiff sender id'et som tal eller tekst afhængigt af hændelsen).
            after_seq: Kun hændelser med ``seq`` større end dette.
            limit: Højeste antal hændelser; de nyeste vinder, når der er flere.
            include_raw: Om hele den oprindelige hændelse skal med under ``raw``.

        Returns:
            Posterne som ``add`` gemte dem, uden ``raw``, medmindre ``include_raw`` er sat.
        """
        with self._lock:
            events = [e for e in self._events if e["seq"] > after_seq]
        if process_instance_id is not None:
            events = [
                e for e in events if str(e.get("process_instance_id")) == str(process_instance_id)
            ]
        events = events[-limit:]
        if include_raw:
            return events
        return [{k: v for k, v in e.items() if k != "raw"} for e in events]

    def clear(self) -> int:
        """Tømmer bufferen og returnerer antallet af fjernede hændelser."""
        with self._lock:
            removed = len(self._events)
            self._events.clear()
        return removed


def _resolve_allowed(hosts: list[str]) -> set[str]:
    """Slår værtsnavnene op og returnerer deres IP-adresser.

    Opslaget sker ved hver forbindelse, så en container med ny IP efter genstart
    stadig genkendes. Navne, der ikke kan slås op, springes over.
    """
    addresses: set[str] = set()
    for host in hosts:
        try:
            for info in socket.getaddrinfo(host, None):
                addresses.add(str(info[4][0]))
        except OSError:
            logger.warning("Could not resolve allowed Spiff event host %s", host)
    return addresses


class SpiffEventListener:
    """Asyncio-TCP-server, der tager imod Spiffs hændelser.

    Attributes:
        host: Adressen, serveren bindes til.
        port: TCP-porten.
        store: Bufferen, hændelserne også lægges i.
        allowed_hosts: Værtsnavne eller IP'er, der må forbinde. Tom liste tillader alle.
        handler: Gemmer og behandler én hændelse (kaldes i en tråd). Rejser den en
            undtagelse, kvitteres hændelsen ikke. ``None`` = kun bufferen.
    """

    def __init__(
        self,
        host: str,
        port: int,
        store: SpiffEventStore,
        allowed_hosts: list[str] | None = None,
        handler: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.store = store
        self.allowed_hosts = allowed_hosts or []
        self.handler = handler
        self._server: asyncio.base_events.Server | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> bool:
        """Binder serveren til porten.

        Returns:
            ``True`` hvis serveren lytter. Kan porten ikke bindes, logges fejlen, og
            API'et kører videre uden lytter.
        """
        try:
            self._server = await asyncio.start_server(
                self._handle, self.host, self.port, limit=MAX_LINE_BYTES
            )
        except OSError as e:
            self.store.stats.last_error = f"bind {self.host}:{self.port}: {e}"
            logger.error("Spiff event listener could not bind %s:%s: %s", self.host, self.port, e)
            return False
        self.store.stats.listening = True
        self.store.stats.address = f"{self.host}:{self.port}"
        logger.info("Spiff event listener on %s:%s", self.host, self.port)
        return True

    async def stop(self) -> None:
        """Lukker serveren og venter på, at den er lukket."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        self.store.stats.listening = False

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Læser én forbindelse til ende; første linje afgør leveringsformen."""
        peername = writer.get_extra_info("peername")
        peer_ip = str(peername[0]) if peername else "?"
        peer = f"{peer_ip}:{peername[1]}" if peername else "?"
        stats = self.store.stats

        if self.allowed_hosts:
            allowed = await asyncio.to_thread(_resolve_allowed, self.allowed_hosts)
            if peer_ip not in allowed:
                stats.connections_rejected += 1
                logger.warning("Spiff event connection from %s rejected (not allowed)", peer)
                writer.close()
                return

        stats.connections_open += 1
        stats.connections_total += 1
        ack_mode = False
        logger.info("Spiff event connection from %s", peer)
        try:
            first = True
            while True:
                try:
                    line = await reader.readline()
                except (asyncio.LimitOverrunError, ValueError):
                    stats.last_error = f"line over {MAX_LINE_BYTES} bytes from {peer}"
                    logger.warning("Spiff event line too long from %s; closing", peer)
                    break
                if not line:
                    break
                line = line.rstrip(b"\r\n")
                if first:
                    first = False
                    if line == ACK_PROTOCOL_LINE:
                        ack_mode = True
                        writer.write(b"READY\n")
                        await writer.drain()
                        logger.info("Spiff event connection from %s uses acknowledgements", peer)
                        continue
                if not line:
                    continue
                reply = await self._receive(line, peer)
                if reply is None:
                    # Ikke gemt: luk uden kvittering, så Spiff sender hændelsen igen.
                    break
                if ack_mode:
                    writer.write(reply)
                    await writer.drain()
        except (ConnectionError, OSError) as e:
            stats.last_error = f"{peer}: {e}"
            logger.info("Spiff event connection from %s ended: %s", peer, e)
        finally:
            stats.connections_open -= 1
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass
            logger.info("Spiff event connection from %s closed", peer)

    async def _receive(self, line: bytes, peer: str) -> bytes | None:
        """Gemmer én hændelseslinje og returnerer kvitteringslinjen til Spiff, eller
        ``None``, når hændelsen ikke kunne gemmes."""
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("not an object")
        except ValueError:
            self.store.stats.events_rejected += 1
            logger.warning("Spiff event from %s is not a JSON object; rejected", peer)
            return b"NACK invalid json\n"
        if not event.get("id"):
            self.store.stats.events_rejected += 1
            logger.warning("Spiff event from %s has no id; rejected", peer)
            return b"NACK event has no id\n"
        if self.handler is not None:
            async with self._lock:
                try:
                    await asyncio.to_thread(self.handler, event)
                except Exception as e:  # noqa: BLE001 - alt, der forhindrer lagring
                    self.store.stats.events_unstored += 1
                    self.store.stats.last_error = f"store {event.get('id')}: {e}"
                    logger.error("Spiff event %s could not be stored: %s", event.get("id"), e)
                    return None
        entry = self.store.add(event, peer)
        logger.info(
            "Spiff event %s instance=%s task_spec=%s task_type=%s state=%s message=%s",
            entry.get("type"),
            entry.get("process_instance_id"),
            entry.get("task_spec"),
            entry.get("task_type"),
            entry.get("state"),
            entry.get("message"),
        )
        return f"ACK {event.get('id')}\n".encode()
