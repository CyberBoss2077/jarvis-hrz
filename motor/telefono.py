"""motor/telefono.py — VIERNES en el teléfono (app web instalable / PWA). Ver docs/telefono.md.

Qué hace
  · Servidor HTTPS + WebSocket (aiohttp) en el mismo bucle asyncio del motor, puerto `telefono.puerto` (8765).
  · El teléfono se EMPAREJA escaneando un QR del panel «Teléfono»: el QR lleva un código de un solo uso (10 min) que se
    cambia por una llave de dispositivo (256 bits). En disco solo se guarda su huella SHA-256 (datos/telefono/).
  · Por el WebSocket: el teléfono manda texto, órdenes («parar») y audio del micrófono (PCM 16 kHz); recibe lo que se
    dice (transcripciones), el estado de VIERNES y su voz (PCM 24 kHz) para oírla allí.
  · Una sola forma de llegar: INTERNET, con Tailscale Funnel. Dirección FIJA https://<pc>.<red>.ts.net con
    certificado válido de verdad: funciona con datos móviles o con cualquier Wi-Fi, el navegador no avisa de nada y
    el teléfono puede INSTALARLA como app (PWA). El teléfono no necesita nada.
    Tailscale va DENTRO del proyecto (datos/tailscale/): se descarga solo la primera vez y corre como proceso normal
    en modo userspace (sin driver, sin servicio, sin administrador, sin reiniciar). Si falta la cuenta (gratis) pide
    iniciar sesión una vez, y si falta permitir Funnel en la cuenta da el enlace. El servidor local (https://127.0.0.1:8765, certificado propio) existe
    únicamente porque Funnel necesita algo a lo que apuntar: nunca se reparte esa dirección al teléfono, porque un
    certificado propio sobre una IP no es de confianza y el navegador no deja instalar la app.

Seguridad: quien tenga una llave de dispositivo puede pedirle a VIERNES lo mismo que tú (abrir programas, enviar
WhatsApp…). Todo (salvo los archivos de la app) exige llave. Quita los dispositivos que no uses desde el panel.
"""
from __future__ import annotations

import asyncio
import base64
import collections
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

RAIZ = Path(__file__).resolve().parent.parent
WEB = Path(__file__).resolve().parent / "telefono_web"
CARPETA = RAIZ / "datos" / "telefono"
DISPOSITIVOS = CARPETA / "dispositivos.json"
CERT, LLAVE = CARPETA / "cert.pem", CARPETA / "llave.pem"

TIPOS = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".webmanifest": "application/manifest+json", ".png": "image/png", ".svg": "image/svg+xml", ".json": "application/json",
         ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".woff2": "font/woff2"}
# Tailscale propio de VIERNES: todo dentro del proyecto, nada instalado en Windows.
TS_DIR = RAIZ / "datos" / "tailscale"
TS_BIN = TS_DIR / "bin"                        # tailscale.exe + tailscaled.exe (se bajan solos la primera vez)
TS_ESTADO = TS_DIR / "estado"                  # cuenta, llave del nodo y configuración del Funnel
TS_SOCK = r"\\.\pipe\jarvis-tailscaled"        # canal propio (no el del Tailscale del sistema)
# NO se renombra con el asistente: es el nombre del equipo en la red de
# Tailscale, y de él sale la dirección pública del teléfono. Cambiarlo registra
# un nodo nuevo y la dirección guardada en el móvil deja de funcionar.
TS_NOMBRE = "jarvis"                           # → https://jarvis.<tu-red>.ts.net
TS_PAQUETES = "https://pkgs.tailscale.com/stable/"
# Versiones de Tailscale con Funnel roto desde fuera (el nombre resuelve pero el TLS se corta: ERR_CONNECTION_CLOSED).
# github.com/tailscale/tailscale/issues/20739 (1.102.1 … 1.102.4). Si la instalada es una de estas, se baja la actual.
TS_VERSIONES_MALAS = re.compile(r"^1\.102\.")
# Comprobación desde internet (la dirección pública, no 127.0.0.1): cada cuánto, y cuánto esperar a que el DNS publique.
VERIF_CADA_S = 600
VERIF_DNS_ESPERA_S = 20 * 60


def _huella(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def ip_local() -> str:
    """IP del PC en la red de casa (la de la tarjeta que sale a internet)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def _qr(texto: str) -> str:
    import qrcode
    img = qrcode.make(texto, box_size=8, border=2)
    b = io.BytesIO()
    img.save(b, format="PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode("ascii")


def _ips_publicas(host: str) -> tuple[list[str], str]:
    """IPv4 de `host` según DNS PÚBLICO (lo que ve un teléfono cualquiera), no el DNS de este PC.

    Se pregunta a dos resolvedores por HTTPS (DoH) por si uno está bloqueado en la red (en España las operadoras
    bloquean rangos de Cloudflare algunos fines de semana). Devuelve (ips, motivo): motivo 'sin_registro' = los
    resolvedores contestaron pero el nombre aún no existe; 'sin_doh' = no se pudo preguntar (se usa el DNS del PC)."""
    import urllib.request
    from urllib.parse import quote
    contestaron = False
    for url in (f"https://dns.google/resolve?name={quote(host)}&type=A",
                f"https://cloudflare-dns.com/dns-query?name={quote(host)}&type=A"):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/dns-json", "User-Agent": "JARVIS-HRZ"})
            d = json.loads(urllib.request.urlopen(req, timeout=8).read())
            contestaron = True
            ips = [a["data"] for a in d.get("Answer", []) if a.get("type") == 1]
            if ips:
                return ips, ""
        except Exception:
            continue
    if contestaron:
        return [], "sin_registro"
    try:
        return sorted({i[4][0] for i in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)}), "sin_doh"
    except Exception:
        return [], "sin_doh"


def probar_publico(host: str, salud_id: str) -> tuple[str, str]:
    """Abre https://<host>/api/salud COMO LO HARÍA EL TELÉFONO (DNS público, certificado verificado, ida y vuelta por
    los servidores de Tailscale) y comprueba que contesta ESTE VIERNES.

    Devuelve (estado, detalle): ok | dns (el nombre aún no está publicado) | tls (la conexión segura se corta: el fallo
    típico de Funnel, el que el teléfono muestra como «no se puede acceder» / ERR_CONNECTION_CLOSED) | reenvio
    (Tailscale contesta pero no llega a VIERNES) | red (no se pudo conectar) | http (respuesta inesperada)."""
    import ssl
    ips, motivo = _ips_publicas(host)
    if not ips:
        return "dns", ("Los DNS públicos todavía no conocen la dirección." if motivo == "sin_registro"
                       else "No pude averiguar la dirección (¿este PC tiene internet?).")
    ultimo = ("red", "No pude conectar.")
    for ip in ips[:3]:
        try:
            crudo = socket.create_connection((ip, 443), timeout=10)
        except OSError as e:
            ultimo = ("red", f"No conecta con {ip}: {e.strerror or e}")
            continue
        try:
            ctx = ssl.create_default_context()
            with ctx.wrap_socket(crudo, server_hostname=host) as s:
                s.settimeout(15)
                s.sendall(f"GET /api/salud HTTP/1.1\r\nHost: {host}\r\nUser-Agent: JARVIS-HRZ\r\n"
                          "Accept: application/json\r\nConnection: close\r\n\r\n".encode())
                datos = b""
                while len(datos) < 65536:
                    trozo = s.recv(4096)
                    if not trozo:
                        break
                    datos += trozo
        except ssl.SSLCertVerificationError as e:
            return "tls", f"Certificado no válido para {host}: {e.verify_message or e}"
        except (ssl.SSLError, ConnectionResetError, ConnectionAbortedError, EOFError) as e:
            ultimo = ("tls", f"La conexión segura se cortó ({type(e).__name__}).")
            continue
        except OSError as e:
            ultimo = ("red", f"Sin respuesta de {ip}: {e.strerror or e}")
            continue
        finally:
            try:
                crudo.close()
            except Exception:
                pass
        cabeza = datos.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        m = re.match(r"HTTP/\d(?:\.\d)?\s+(\d{3})", cabeza)
        codigo = int(m.group(1)) if m else 0
        if codigo == 200 and salud_id.encode() in datos:
            return "ok", ""
        if codigo == 200 and b'"jarvis"' in datos:
            return "http", "En esa dirección contesta OTRO VIERNES (otra instalación conectada a la misma cuenta)."
        if codigo in (502, 503, 504):
            return "reenvio", f"Tailscale contesta ({codigo}) pero no llega a VIERNES."
        if codigo == 0:
            ultimo = ("tls", "La conexión se cerró sin respuesta.")
            continue
        return "http", f"Respuesta inesperada ({codigo})."
    return ultimo


def _certificado(ip: str) -> None:
    """Certificado propio (10 años) para localhost + la IP de casa. Se rehace si cambia la IP."""
    marca = CARPETA / "cert_ip.txt"
    if CERT.exists() and LLAVE.exists() and marca.exists() and marca.read_text(encoding="utf-8").strip() == ip:
        return
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    CARPETA.mkdir(parents=True, exist_ok=True)
    clave = ec.generate_private_key(ec.SECP256R1())
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "JARVIS-HRZ")])
    alt = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    try:
        alt.append(x509.IPAddress(ipaddress.ip_address(ip)))
    except ValueError:
        pass
    ahora = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nombre).issuer_name(nombre).public_key(clave.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(ahora - timedelta(days=1))
            .not_valid_after(ahora + timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .sign(clave, hashes.SHA256()))
    LLAVE.write_bytes(clave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    CERT.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    marca.write_text(ip, encoding="utf-8")


class Cliente:
    def __init__(self, ws, disp: dict):
        self.ws, self.disp = ws, disp
        self.cola: asyncio.Queue = asyncio.Queue(maxsize=400)
        self.tirados = 0                                    # trozos perdidos por cola llena (diagnóstico)
        self.voz = True                       # quiere oír a VIERNES en el teléfono
        self.capturando = False               # hay una captura de la pantalla del PC en curso para este teléfono


# Tarjetas visuales que el teléfono sabe pintar (clima, periódico de noticias, perfil de una persona, pantalla del PC).
CLASES_TARJETA = ("clima", "noticias", "perfil", "pantalla")
_RE_TRASPASO = re.compile(r"[\w-]{16,40}")


class Telefono:
    def __init__(self, cfg: dict, log: Callable[[str], None], *, texto: Callable[[str], None],
                 audio: Callable[[bytes], None], hablar_ini: Callable[[], None], hablar_fin: Callable[[], None],
                 parar: Callable[[], None], estado: Callable[[], str], al_cambiar: Callable[[], None] = lambda: None):
        self.cfg = cfg
        self._log = log
        self._texto, self._audio, self._ini, self._fin, self._parar = texto, audio, hablar_ini, hablar_fin, parar
        self._estado = estado
        self._al_cambiar = al_cambiar
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.clientes: set[Cliente] = set()
        self.historial: collections.deque = collections.deque(maxlen=60)
        self._turno: Optional[dict] = None
        self.codigo, self._codigo_hasta = "", 0.0
        self._fallos: dict[str, list[float]] = {}
        self.disp = self._leer()
        self.t_uso = 0.0                      # último momento en que el teléfono habló o escribió
        self.puerto = int(cfg.get("puerto", 8765))
        self.ip = ip_local()
        self.error = ""
        # Acceso por internet (Tailscale Funnel):
        #   apagado | instalando (descarga única) | iniciando | sesion (falta la cuenta) | habilitar (falta permitir
        #   Funnel en la cuenta) | activo | error
        self.fijo_url, self.fijo_estado, self.fijo_aviso, self.fijo_enlace = "", "apagado", "", ""
        self._fijo_proc = None
        self._ts_proc = None                  # nuestro tailscaled (proceso normal, se cierra con VIERNES)
        self._ts_log = None
        self._ocupado = False
        self._sesion_activa = False
        self._tarea_fijo: Optional[asyncio.Task] = None
        # ¿Se llega de verdad desde internet? `funnel` puede terminar bien y aun así la dirección no responder fuera
        # (DNS sin publicar, regresión de Tailscale, el nodo dejó de ser destino del Funnel…). Lo comprueba el PC
        # contra su propia dirección pública y, si falla, se repara solo (ver _vigilar_publico).
        self.fijo_verif: dict = {"estado": "", "detalle": "", "cuando": 0.0}
        self._salud_id = secrets.token_hex(8)    # para saber que quien contesta es ESTE VIERNES
        self._tarea_verif: Optional[asyncio.Task] = None
        self._reparaciones = 0
        self._runner = None
        # Captura de la pantalla del PC para el teléfono: (opciones) -> {"jpeg": bytes, "titulo", "monitor", "monitores"}
        # o None. La pone el motor; se ejecuta en un hilo aparte (mss + PIL).
        self.captura: Optional[Callable[[dict], Optional[dict]]] = None
        self.tarjetas: collections.deque = collections.deque(maxlen=8)   # últimas tarjetas (salvo capturas): historial
        # iPhone: la app instalada en la pantalla de inicio NO comparte almacenamiento con Safari, así que la llave
        # emparejada en Safari no llega a la app. Un «traspaso» es un código de un solo uso (30 min) que la app
        # instalada cambia por su propia llave. código -> (vence, id del dispositivo que lo pidió)
        self._traspasos: dict[str, tuple[float, str]] = {}
        self.nuevo_codigo()

    # ------------------------------------------------------------------ dispositivos y emparejamiento
    def _leer(self) -> list:
        try:
            return json.loads(DISPOSITIVOS.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _guardar(self) -> None:
        CARPETA.mkdir(parents=True, exist_ok=True)
        tmp = DISPOSITIVOS.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.disp, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(DISPOSITIVOS)

    def nuevo_codigo(self) -> str:
        self.codigo = secrets.token_urlsafe(9)
        self._codigo_hasta = time.time() + 600
        return self.codigo

    def _codigo_vigente(self) -> str:
        if time.time() > self._codigo_hasta:
            self.nuevo_codigo()
        return self.codigo

    def quitar(self, disp_id: str) -> bool:
        antes = len(self.disp)
        self.disp = [d for d in self.disp if d["id"] != disp_id]
        self._guardar()
        for c in list(self.clientes):                       # se cierra su conexión al instante
            if c.disp["id"] == disp_id and self.loop:
                asyncio.run_coroutine_threadsafe(c.ws.close(code=4001, message=b"revocado"), self.loop)
        return len(self.disp) != antes

    def _por_token(self, token: str) -> Optional[dict]:
        h = _huella(token or "")
        return next((d for d in self.disp if secrets.compare_digest(d["huella"], h)), None)

    # ------------------------------------------------------------------ estado para el panel del PC
    def estado_panel(self) -> dict:
        """Todo lo que el panel «Teléfono» necesita: la dirección de internet, el QR y cómo va la preparación."""
        base = self.fijo_url
        enlace = f"{base}/#p={self._codigo_vigente()}" if base else ""
        return {"ok": True, "url": base, "enlace": enlace, "qr": _qr(enlace) if enlace else "",
                "codigo_expira": int(self._codigo_hasta - time.time()), "error": self.error,
                "internet": {"estado": self.fijo_estado, "url": self.fijo_url, "aviso": self.fijo_aviso,
                             "enlace": self.fijo_enlace, "disponible": bool(self._tailscale()),
                             # el enlace de Tailscale como QR: se abre en el teléfono, sin pestañas en el PC
                             "qr_enlace": _qr(self.fijo_enlace) if self.fijo_enlace else "",
                             # ¿responde de verdad desde internet? (estado, detalle, cuándo se probó)
                             "verificacion": dict(self.fijo_verif),
                             "aviso_nombre": self._aviso_nombre()},
                "conectados": sorted({c.disp["id"] for c in self.clientes}),
                "silenciar_pc": bool(self.cfg.get("silenciar_pc", True)),
                "dispositivos": [{k: d.get(k) for k in ("id", "nombre", "creado", "ultimo")} for d in self.disp]}

    def _aviso_nombre(self) -> str:
        """Si el equipo no quedó como «jarvis» (p. ej. «jarvis-1»), la dirección CAMBIÓ: hay otro «jarvis» en la cuenta
        de Tailscale (casi siempre el de una instalación anterior). Una app ya instalada en el teléfono apunta a la
        dirección vieja y dirá que no llega al PC: hay que volver a escanear el QR."""
        host = self.fijo_url.removeprefix("https://")
        primero = host.split(".", 1)[0]
        if not host or primero == TS_NOMBRE:
            return ""
        return f"Dirección nueva («{primero}»): si el teléfono ya tenía VIERNES, escanea este QR otra vez."

    # ------------------------------------------------------------------ uso desde el motor
    def activo(self) -> bool:
        """Un teléfono conectado lo usó hace poco: su voz va al teléfono (y el PC calla, si así se configuró)."""
        return bool(self.clientes) and time.monotonic() - self.t_uso < float(self.cfg.get("ventana_s", 120))

    def silenciar_pc(self) -> bool:
        return self.activo() and bool(self.cfg.get("silenciar_pc", True)) and any(c.voz for c in self.clientes)

    def _emitir(self, msg, binario: bool = False, solo_voz: bool = False) -> None:
        if not self.clientes or self.loop is None:
            return

        def _poner():
            for c in list(self.clientes):
                if solo_voz and not c.voz:
                    continue
                try:
                    c.cola.put_nowait((binario, msg))
                except asyncio.QueueFull:
                    c.tirados += 1                          # teléfono lento: se pierde ese trozo
        try:
            self.loop.call_soon_threadsafe(_poner)
        except RuntimeError:
            pass

    def audio_jarvis(self, pcm: bytes) -> None:
        if self.activo():
            self._emitir(pcm, binario=True, solo_voz=True)

    def texto(self, rol: str, t: str) -> None:
        """Transcripciones que llegan por trozos: se juntan por turno (también para el historial)."""
        if not t:
            return
        if self._turno is None or self._turno["rol"] != rol:
            self._turno = {"rol": rol, "texto": "", "t": time.time()}
            self.historial.append(self._turno)
        self._turno["texto"] += t
        self._emitir(json.dumps({"tipo": "texto", "rol": rol, "trozo": t}))

    def fin_turno(self) -> None:
        self._turno = None
        self._emitir(json.dumps({"tipo": "fin_turno"}))

    def estado(self, e: str, voz: str = "") -> None:
        """`e`: estado de la esfera (puede ser MUTED). `voz`: si VIERNES habla/piensa de verdad (cierre de tarjetas)."""
        self._emitir(json.dumps({"tipo": "estado", "estado": e, "voz": voz or e}))

    def interrumpido(self) -> None:
        self._emitir(json.dumps({"tipo": "cortar_voz"}))

    def cerrar_tarjetas(self) -> None:
        """Interrupción confirmada: el teléfono quita la tarjeta que abrió VIERNES por voz (no las abiertas a mano)."""
        self._emitir(json.dumps({"tipo": "cerrar_tarjetas"}))

    def conectado(self) -> bool:
        return bool(self.clientes)

    def tarjeta(self, clase: str, datos: dict) -> bool:
        """Tarjeta visual para el teléfono (clima, noticias, perfil, pantalla). Se puede llamar desde cualquier hilo.
        Devuelve True si el teléfono es el que se está usando ahora (entonces el PC no necesita mostrarla)."""
        if clase not in CLASES_TARJETA or not isinstance(datos, dict):
            return False
        msg = {"tipo": "tarjeta", "clase": clase, "datos": datos, "t": time.time()}
        if clase != "pantalla":                                # las capturas pesan: no van al historial
            self.tarjetas.append(msg)
        try:
            self._emitir(json.dumps(msg, ensure_ascii=False, default=str))
        except (TypeError, ValueError) as e:
            self._log(f"[TELEFONO] tarjeta «{clase}» no serializable: {e}")
            return False
        return self.activo()

    def actividad(self, clave: str, titulo: str, estado: str = "trabajando", detalle: str = "") -> None:
        """Lo que VIERNES está haciendo ahora («Consultando el clima»…): el teléfono lo muestra mientras trabaja."""
        self._emitir(json.dumps({"tipo": "actividad", "clave": clave, "titulo": titulo[:80], "detalle": detalle[:120],
                                 "estado": estado}, ensure_ascii=False))

    async def _enviar_captura(self, c: "Cliente", d: dict) -> None:
        """El teléfono pidió ver la pantalla del PC (botón «Ver mi PC» o visor en vivo). Una a la vez por teléfono:
        si llega otra petición mientras se captura, se ignora (el visor en vivo pide la siguiente al recibirla)."""
        if self.captura is None or c.capturando:
            return
        c.capturando = True
        try:
            opciones = {"monitor": d.get("monitor"), "calidad": str(d.get("calidad") or "normal")}
            r = await asyncio.to_thread(self.captura, opciones)
            if not r or not r.get("jpeg"):
                await c.ws.send_str(json.dumps({"tipo": "aviso", "texto": "No pude capturar la pantalla del PC."}))
                return
            datos = {"img": "data:image/jpeg;base64," + base64.b64encode(r["jpeg"]).decode("ascii"),
                     "titulo": r.get("titulo", ""), "monitor": r.get("monitor", 1), "monitores": r.get("monitores", 1),
                     "ancho": r.get("ancho", 0), "alto": r.get("alto", 0), "vivo": bool(d.get("vivo")),
                     "origen": "telefono"}
            if not c.ws.closed:
                await c.ws.send_str(json.dumps({"tipo": "tarjeta", "clase": "pantalla", "datos": datos, "t": time.time()},
                                               ensure_ascii=False))
        except Exception as e:
            self._log(f"[TELEFONO] captura para el teléfono falló: {type(e).__name__}: {e}")
        finally:
            c.capturando = False

    def _nuevo_traspaso(self, disp_id: str) -> str:
        ahora = time.time()
        self._traspasos = {k: v for k, v in self._traspasos.items() if v[0] > ahora}
        cod = secrets.token_urlsafe(18)
        self._traspasos[cod] = (ahora + 1800, disp_id)
        return cod

    # ------------------------------------------------------------------ servidor
    async def iniciar(self) -> None:
        from aiohttp import web
        import ssl
        self.loop = asyncio.get_running_loop()
        try:
            _certificado(self.ip)
            ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ctx.load_cert_chain(str(CERT), str(LLAVE))
            app = web.Application(client_max_size=2 * 1024 * 1024)
            app.router.add_post("/api/emparejar", self._emparejar)
            app.router.add_get("/api/salud", self._salud)
            app.router.add_get("/ws", self._ws)
            app.router.add_get("/{archivo:.*}", self._archivo)
            self._runner = web.AppRunner(app, access_log=None)
            await self._runner.setup()
            await web.TCPSite(self._runner, "0.0.0.0", self.puerto, ssl_context=ctx).start()
            self._log(f"[TELEFONO] Servidor local listo en https://127.0.0.1:{self.puerto} (lo publica Tailscale).")
        except Exception as e:
            self.error = f"No pude abrir el servidor del teléfono: {type(e).__name__}: {e}"
            self._log("[TELEFONO] " + self.error)
            return
        # Único modo: internet. Se prepara solo al arrancar (instala Tailscale si falta, publica el Funnel).
        self._tarea_fijo = asyncio.create_task(self.fijo(True))

    def cerrar_procesos(self) -> None:
        """Al cerrar VIERNES: mata al instante nuestro tailscaled y la orden en curso. Se puede llamar desde cualquier
        hilo (usa el pid, no el transporte de asyncio). La cuenta y el Funnel quedan guardados en datos/tailscale.

        Además se barre por si queda algún tailscaled NUESTRO sin referencia: `_demonio()` reutiliza el que ya esté
        vivo (si VIERNES se cerró mal), y entonces `_ts_proc` es None y antes se quedaba abierto para siempre. Se
        filtra por la ruta del ejecutable, así que un Tailscale instalado en Windows no se toca."""
        import signal
        for nombre in ("_fijo_proc", "_ts_proc"):
            p = getattr(self, nombre)
            if p is not None and p.returncode is None:
                try:
                    os.kill(p.pid, signal.SIGTERM)                # en Windows = TerminateProcess
                except OSError:
                    pass
        try:
            import psutil
            mio = str(TS_BIN).lower()
            for p in psutil.process_iter(["name", "exe"]):
                if p.info["name"] == "tailscaled.exe" and mio in str(p.info["exe"] or "").lower():
                    p.kill()
        except Exception:
            pass

    async def detener(self) -> None:
        for nombre in ("_tarea_fijo", "_tarea_verif"):
            t = getattr(self, nombre)
            setattr(self, nombre, None)
            if t is not None and not t.done():
                t.cancel()
        for nombre in ("_fijo_proc", "_ts_proc"):          # la orden en curso y nuestro tailscaled
            p = getattr(self, nombre)
            setattr(self, nombre, None)
            if p is not None and p.returncode is None:
                p.kill()
                try:
                    await asyncio.wait_for(p.wait(), 5)
                except asyncio.TimeoutError:
                    pass
        if self._ts_log is not None:
            self._ts_log.close()
            self._ts_log = None
        if self._runner is not None:
            await self._runner.cleanup()

    async def _archivo(self, req):
        from aiohttp import web
        nombre = req.match_info.get("archivo") or "index.html"
        if nombre in ("", "/"):
            nombre = "index.html"
        ruta = (WEB / nombre).resolve()
        if WEB.resolve() not in ruta.parents or not ruta.is_file():      # nada fuera de telefono_web/
            ruta = WEB / "index.html"
        cab = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
        if ruta.name == "sw.js":
            cab["Service-Worker-Allowed"] = "/"
        t = req.query.get("t", "")
        if ruta.name == "manifest.webmanifest" and t and _RE_TRASPASO.fullmatch(t):
            # iPhone: la app que se añada a la pantalla de inicio abre con su código de traspaso (ver _traspasos).
            try:
                man = json.loads(ruta.read_text(encoding="utf-8"))
                man["start_url"] = f"/?t={t}"
                return web.json_response(man, content_type="application/manifest+json",
                                         headers={**cab, "Cache-Control": "no-store"})
            except Exception:
                pass
        return web.Response(body=ruta.read_bytes(), content_type=TIPOS.get(ruta.suffix, "application/octet-stream").split(";")[0],
                            charset="utf-8" if "charset" in TIPOS.get(ruta.suffix, "") else None, headers=cab)

    async def _salud(self, req):
        """Lo usa la comprobación desde internet (y la app, para distinguir «PC apagado» de «sin red»). No da datos."""
        from aiohttp import web
        return web.json_response({"ok": True, "jarvis": self._salud_id}, headers={"Cache-Control": "no-store"})

    def _limite(self, ip: str) -> bool:
        ahora = time.time()
        f = [t for t in self._fallos.get(ip, []) if ahora - t < 300]
        self._fallos[ip] = f
        return len(f) >= 8

    async def _emparejar(self, req):
        from aiohttp import web
        ip = req.remote or "?"
        if ip in ("127.0.0.1", "::1"):                     # solo los túneles locales pueden decir de dónde viene
            reenvio = req.headers.get("CF-Connecting-IP") or (req.headers.get("X-Forwarded-For") or "").split(",")[0]
            ip = reenvio.strip() or ip
        if self._limite(ip):
            return web.json_response({"ok": False, "error": "Demasiados intentos. Espera unos minutos."}, status=429)
        try:
            datos = await req.json()
        except Exception:
            datos = {}
        cod = str(datos.get("codigo") or "")
        tras = str(datos.get("traspaso") or "")
        sufijo = ""
        if tras:
            # La app instalada (iPhone) cambia el código de traspaso que pidió Safari por su propia llave.
            ahora = time.time()
            v = self._traspasos.pop(tras, None) if _RE_TRASPASO.fullmatch(tras) else None
            if v is None or v[0] < ahora or not any(d["id"] == v[1] for d in self.disp):
                self._fallos.setdefault(ip, []).append(ahora)
                return web.json_response({"ok": False, "error": "El enlace de instalación venció. Abre VIERNES en Safari "
                                                                "y vuelve a pulsar «Instalar»."}, status=403)
            sufijo = " · app"
        elif not cod or time.time() > self._codigo_hasta or not secrets.compare_digest(cod, self.codigo):
            self._fallos.setdefault(ip, []).append(time.time())
            return web.json_response({"ok": False, "error": "Código vencido o no válido. Genera uno nuevo en el PC."}, status=403)
        token = secrets.token_urlsafe(32)
        nombre = re.sub(r"[^\w .,·()\-áéíóúñÁÉÍÓÚÑ]", "", str(datos.get("nombre") or "Teléfono"))[:34].strip() or "Teléfono"
        nombre += sufijo
        d = {"id": secrets.token_hex(6), "nombre": nombre, "huella": _huella(token),
             "creado": time.strftime("%d/%m/%Y %H:%M"), "ultimo": ""}
        self.disp.append(d)
        self._guardar()
        if not tras:
            self.nuevo_codigo()                               # un solo uso
        self._log(f"[TELEFONO] Dispositivo emparejado: {nombre}.")
        self._al_cambiar()
        return web.json_response({"ok": True, "token": token, "nombre": nombre},
                                 headers={"Cache-Control": "no-store"})

    async def _ws(self, req):
        from aiohttp import web, WSMsgType
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=1024 * 1024)
        await ws.prepare(req)
        try:
            hola = await asyncio.wait_for(ws.receive(), timeout=8)
            datos = json.loads(hola.data) if hola.type == WSMsgType.TEXT else {}
        except Exception:
            datos = {}
        disp = self._por_token(str(datos.get("token") or ""))
        if datos.get("tipo") != "hola" or disp is None:
            await ws.send_str(json.dumps({"tipo": "error", "codigo": "llave", "error": "Este teléfono no está emparejado."}))
            await ws.close(code=4001)
            return ws
        disp["ultimo"] = time.strftime("%d/%m/%Y %H:%M")
        self._guardar()
        c = Cliente(ws, disp)
        c.voz = bool(datos.get("voz", True))
        self.clientes.add(c)
        self._al_cambiar()
        self._log(f"[TELEFONO] Conectado: {disp['nombre']}.")
        enviador = asyncio.create_task(self._enviar(c))
        await ws.send_str(json.dumps({"tipo": "bienvenida", "nombre": disp["nombre"], "estado": self._estado(),
                                      "silenciar_pc": bool(self.cfg.get("silenciar_pc", True)),
                                      "historial": [{"rol": h["rol"], "texto": h["texto"], "t": h["t"]} for h in self.historial],
                                      "tarjetas": list(self.tarjetas)}, ensure_ascii=False, default=str))
        hablando = False
        try:
            async for m in ws:
                if m.type == WSMsgType.BINARY:
                    if hablando:
                        self.t_uso = time.monotonic()
                        self._audio(m.data)
                    continue
                if m.type != WSMsgType.TEXT:
                    continue
                try:
                    d = json.loads(m.data)
                except Exception:
                    continue
                t = d.get("tipo")
                if t == "texto" and str(d.get("texto") or "").strip():
                    self.t_uso = time.monotonic()
                    self._texto(str(d["texto"]).strip()[:4000])
                elif t == "hablar_ini":
                    self.t_uso = time.monotonic()
                    hablando = True
                    self._ini()
                elif t == "hablar_fin":
                    hablando = False
                    self._fin()
                elif t == "parar":
                    self._parar()
                    self.interrumpido()
                elif t == "ajustes":
                    if "voz" in d:
                        c.voz = bool(d["voz"])
                    if "silenciar_pc" in d:
                        self.cfg["silenciar_pc"] = bool(d["silenciar_pc"])
                        try:                                # queda guardado, igual que desde el panel del PC
                            from . import config
                            config.guardar_cambios({"telefono": {"silenciar_pc": self.cfg["silenciar_pc"]}})
                        except Exception as e:
                            self._log(f"[TELEFONO] no pude guardar «silenciar PC»: {e}")
                        self._al_cambiar()
                elif t == "ping":
                    await ws.send_str(json.dumps({"tipo": "pong", "estado": self._estado()}))
                elif t == "diag":                           # cómo le llega la voz al teléfono (ver app.js «diagnóstico»)
                    try:
                        from . import metricas
                        fila = {k: v for k, v in list(d.items())[:40]
                                if k != "tipo" and isinstance(v, (int, float, str, bool)) and len(str(v)) <= 80}
                        metricas.registrar("tel_diag", **fila, cola=c.cola.qsize(), tirados_pc=c.tirados)
                        c.tirados = 0
                    except Exception:
                        pass
                elif t == "pantalla":                       # «Ver mi PC»: captura directa, sin pasar por el modelo
                    asyncio.create_task(self._enviar_captura(c, d))
                elif t == "traspaso":                       # iPhone: código para que la app instalada se empareje
                    await ws.send_str(json.dumps({"tipo": "traspaso", "codigo": self._nuevo_traspaso(disp["id"])}))
        finally:
            if hablando:
                self._fin()
            self.clientes.discard(c)
            enviador.cancel()
            self._al_cambiar()
            self._log(f"[TELEFONO] Desconectado: {disp['nombre']}.")
        return ws

    async def _enviar(self, c: Cliente) -> None:
        try:
            while True:
                binario, msg = await c.cola.get()
                if c.ws.closed:
                    return
                if binario:
                    await c.ws.send_bytes(msg)
                else:
                    await c.ws.send_str(msg)
        except (asyncio.CancelledError, ConnectionResetError):
            pass
        except Exception:
            pass


    # ------------------------------------------------------------------ Tailscale propio (internet, dirección fija)
    # VIERNES lleva su PROPIO Tailscale dentro del proyecto (datos/tailscale/): no se instala nada en Windows, no
    # hay driver, ni servicio, ni administrador, ni reinicio. `tailscaled` corre como un proceso normal en modo
    # «userspace-networking» (la red virtual va dentro del proceso, sin adaptador de red) y con su propio canal
    # (`--socket`), así que no choca con un Tailscale del sistema si lo hubiera.
    @staticmethod
    def _tailscale() -> str:
        exe = TS_BIN / "tailscale.exe"
        return str(exe) if exe.exists() and (TS_BIN / "tailscaled.exe").exists() else ""

    @staticmethod
    async def _correr(exe: str, *args: str, timeout: float = 15) -> tuple[int, str]:
        """Ejecuta un programa sin abrir ventana y devuelve (código, salida)."""
        import subprocess
        p = await asyncio.create_subprocess_exec(exe, *args, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.STDOUT,
                                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            out, _ = await asyncio.wait_for(p.communicate(), timeout)
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
            return -1, ""
        return p.returncode or 0, out.decode("utf-8", "replace")

    async def _ts(self, *args: str, timeout: float = 15) -> tuple[int, str]:
        exe = self._tailscale()
        if not exe:
            return -1, ""
        return await self._correr(exe, f"--socket={TS_SOCK}", *args, timeout=timeout)

    def _fijo(self, estado: str, aviso: str = "", enlace: str = "") -> None:
        self.fijo_estado, self.fijo_aviso, self.fijo_enlace = estado, aviso, enlace
        self._al_cambiar()

    async def _descargar(self) -> bool:
        """Baja Tailscale oficial (pkgs.tailscale.com) y saca solo los dos .exe a datos/tailscale/bin.
        `msiexec /a` es una extracción administrativa: copia los archivos del MSI a una carpeta SIN instalar
        nada (ni driver, ni servicio, ni registro) y funciona sin ser administrador. ~40 MB, una sola vez."""
        import urllib.request
        self._fijo("instalando", "Preparando la conexión por internet (descarga única de ~40 MB)…")
        tmp = TS_DIR / "descarga"
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True, exist_ok=True)

            def _bajar() -> Path:
                info = json.loads(urllib.request.urlopen(TS_PAQUETES + "?mode=json", timeout=30).read())
                msi = (info.get("MSIs") or {}).get("amd64")
                if not msi or not re.fullmatch(r"tailscale-setup-[\d.]+-amd64\.msi", msi):
                    raise RuntimeError("pkgs.tailscale.com no dio un instalador válido")
                destino = tmp / msi
                urllib.request.urlretrieve(TS_PAQUETES + msi, destino)
                return destino

            msi = await asyncio.to_thread(_bajar)
            self._log(f"[TELEFONO] Descargado {msi.name}; extrayendo (sin instalar)…")
            cod, out = await self._correr("msiexec", "/a", str(msi), "/qn", f"TARGETDIR={tmp / 'x'}", timeout=300)
            hallados = {p.name.lower(): p for p in (tmp / "x").rglob("*.exe")}
            if cod != 0 or "tailscale.exe" not in hallados or "tailscaled.exe" not in hallados:
                raise RuntimeError(f"no pude extraer el instalador (código {cod}) {out.strip()[:120]}")
            TS_BIN.mkdir(parents=True, exist_ok=True)
            for n in ("tailscale.exe", "tailscaled.exe"):
                shutil.copy2(hallados[n], TS_BIN / n)
        except Exception as e:
            self._fijo("error", f"No pude preparar la conexión por internet: {e}"[:220])
            self._log(f"[TELEFONO] descarga de Tailscale falló: {type(e).__name__}: {e}")
            return False
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self._log("[TELEFONO] Tailscale propio listo en datos/tailscale/bin.")
        return True

    async def _backend(self, esperar: float = 0) -> tuple[bool, dict]:
        """`tailscale status --json` contra NUESTRO tailscaled. (False, {}) = no contesta (no está corriendo).
        Con `esperar`, aguanta mientras el backend arranca (NoState/Starting) hasta tener un estado útil."""
        fin = time.monotonic() + esperar
        while True:
            cod, out = await self._ts("status", "--peers=false", "--json", timeout=10)
            st: dict = {}
            if cod == 0:
                try:
                    st = json.loads(out)
                except Exception:
                    st = {}
            listo = cod == 0 and st.get("BackendState") not in (None, "NoState", "Starting")
            if listo or time.monotonic() >= fin:
                return cod == 0, st
            await asyncio.sleep(1)

    async def _demonio(self) -> bool:
        """Arranca nuestro tailscaled si no está ya (si VIERNES se cerró mal, el anterior sigue vivo y se reutiliza)."""
        vivo, _ = await self._backend()
        if vivo:
            return True
        import subprocess
        TS_ESTADO.mkdir(parents=True, exist_ok=True)
        if self._ts_log is None:
            self._ts_log = open(TS_DIR / "tailscaled.log", "ab")
        self._ts_proc = await asyncio.create_subprocess_exec(
            str(TS_BIN / "tailscaled.exe"),
            "--tun=userspace-networking",          # sin adaptador de red: nada de driver ni de reinicio
            f"--statedir={TS_ESTADO}",              # la cuenta y la configuración quedan en el proyecto
            f"--socket={TS_SOCK}",                  # canal propio: no choca con un Tailscale del sistema
            "--port=0",                             # puerto UDP libre cualquiera
            "--windows-mode=dev",                   # proceso normal, no servicio de Windows
            stdout=self._ts_log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        vivo, _ = await self._backend(esperar=20)
        if not vivo:
            cola = ""
            try:
                cola = (TS_DIR / "tailscaled.log").read_text("utf-8", "replace").strip().splitlines()[-1]
            except Exception:
                pass
            self._fijo("error", ("No arrancó el motor de conexión: " + cola)[:220])
            return False
        return True

    async def fijo(self, activo: bool) -> dict:
        """Publica el servidor del teléfono en https://jarvis.<tu-red>.ts.net (Tailscale Funnel, certificado válido).
        Cadena completa, sola: descarga Tailscale al proyecto si falta → arranca su tailscaled → inicia sesión (da
        el enlace de la cuenta gratuita, una vez) → `funnel --bg`. La cuenta y el Funnel quedan guardados en
        datos/tailscale/estado, así que en los siguientes arranques todo vuelve solo y con la MISMA dirección."""
        if not activo:
            p, self._fijo_proc = self._fijo_proc, None
            if p is not None and p.returncode is None:
                p.kill()
                await p.wait()
            await self._ts("funnel", "--https=443", "off")
            if self._tarea_verif is not None and not self._tarea_verif.done():
                self._tarea_verif.cancel()
            self.fijo_verif = {"estado": "", "detalle": "", "cuando": 0.0}
            self.fijo_url = ""
            self._fijo("apagado")
            return {"ok": True}
        if self._fijo_proc is not None and self._fijo_proc.returncode is None:
            return {"ok": True}                              # ya está en marcha (sesión o publicando)
        if self._ocupado:
            return {"ok": True}                              # descargando o arrancando
        self._ocupado = True
        try:
            if not self._tailscale() and not await self._descargar():
                return {"ok": False, "error": self.fijo_aviso}
            # La copia de Tailscale no se actualizaba nunca: quien la bajó con una versión con Funnel roto (1.102.x)
            # se quedaba con «no se puede acceder» para siempre. Se cambia por la actual si esa no está también rota.
            v = await self._version_instalada()
            if TS_VERSIONES_MALAS.match(v):
                nueva = await self._version_disponible()
                if nueva and not TS_VERSIONES_MALAS.match(nueva):
                    self._log(f"[TELEFONO] Tailscale {v} tiene Funnel roto desde internet; actualizo a {nueva}.")
                    await self._cambiar_binarios()
            self._fijo("iniciando", "Arrancando la conexión por internet (puede tardar hasta un minuto)…")
            if not await self._demonio():
                return {"ok": False, "error": self.fijo_aviso}
            _, st = await self._backend(esperar=15)
        finally:
            self._ocupado = False
        if st.get("BackendState") != "Running":
            self._fijo("iniciando", "Conectando con tu cuenta de Tailscale…")
            asyncio.create_task(self._sesion())
            return {"ok": True}
        nombre = str((st.get("Self") or {}).get("DNSName") or "").rstrip(".")
        if not nombre:
            self._fijo("error", "Activa MagicDNS en tu cuenta de Tailscale (login.tailscale.com → DNS).")
            return {"ok": False, "error": self.fijo_aviso}
        self._fijo("iniciando", "Publicando VIERNES en internet…")
        asyncio.create_task(self._publicar(nombre))
        return {"ok": True}

    async def _seguir(self, args: list, estado_enlace: str, aviso_enlace: str) -> tuple[int, str]:
        """Corre una orden de tailscale que puede quedarse esperando a que aceptes algo en la web: si imprime un
        enlace de login.tailscale.com, el panel lo muestra; cuando aceptas, la orden termina sola."""
        import subprocess
        p = self._fijo_proc = await asyncio.create_subprocess_exec(
            self._tailscale(), f"--socket={TS_SOCK}", *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        enlace = re.compile(r"https://login\.tailscale\.com/\S+")
        texto = ""
        try:
            while True:
                linea = await asyncio.wait_for(p.stdout.readline(), 900)
                if not linea:
                    break
                l = linea.decode("utf-8", "replace")
                texto += l
                m = enlace.search(l)
                if m:
                    self._fijo(estado_enlace, aviso_enlace, m.group(0))
                    self._log(f"[TELEFONO] Tailscale pide aceptar en la web: {m.group(0)}")
            await p.wait()
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
        if self._fijo_proc is not p:
            return -2, texto                                 # lo cortaron (apagar / cerrar VIERNES)
        self._fijo_proc = None
        return p.returncode or 0, texto

    @staticmethod
    def _ultima(texto: str) -> str:
        return next((x for x in reversed(texto.strip().splitlines()) if x.strip()), "")

    async def _sesion(self) -> None:
        """Inicio de sesión (cuenta gratuita, una sola vez). El equipo se llama «jarvis» en tu red, de ahí la
        dirección fija https://jarvis.<tu-red>.ts.net.

        No se depende de lo que haga la orden `tailscale up`: en Windows tailscaled apaga la sesión en cuanto se
        desconecta la orden que la pidió (por eso antes volvía a «Arrancando…» sin fin). Con `--unattended` el
        motor sigue solo, y VIERNES lee el estado directamente (enlace de login y «Running») cada 2 s."""
        import subprocess
        if self._sesion_activa:
            return
        self._sesion_activa = True
        orden = None
        try:
            orden = await asyncio.create_subprocess_exec(
                self._tailscale(), f"--socket={TS_SOCK}", "up", "--unattended", f"--hostname={TS_NOMBRE}",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            fin = time.monotonic() + 900                      # 15 min para iniciar sesión
            while time.monotonic() < fin:
                if self.fijo_estado == "apagado" or self._ts_proc is None and not (await self._backend())[0]:
                    return
                _, st = await self._backend()
                estado, url = st.get("BackendState"), str(st.get("AuthURL") or "")
                if estado == "Running":
                    break
                if url.startswith("https://login.tailscale.com/") and url != self.fijo_enlace:
                    if (TS_ESTADO / ".jarvis_publicado").exists():
                        # Ya funcionó antes: la sesión CADUCÓ (Tailscale caduca la llave del equipo cada 180 días). Con
                        # la sesión caducada la dirección no responde y el teléfono dice que no llega al PC.
                        aviso = "La sesión de Tailscale caducó. Inicia sesión otra vez."
                    else:
                        aviso = "Inicia sesión en Tailscale (gratis, una sola vez)."
                    self._fijo("sesion", aviso, url)
                    self._log(f"[TELEFONO] Tailscale pide iniciar sesión: {url}")
                await asyncio.sleep(2)
            else:
                self._fijo("error", "Pasaron 15 minutos sin iniciar sesión. Pulsa «Reintentar» para empezar de nuevo.")
                return
        finally:
            self._sesion_activa = False
            if orden is not None and orden.returncode is None:
                orden.kill()
        self._log("[TELEFONO] Sesión de Tailscale lista.")
        await self.fijo(True)                                  # ya hay sesión: seguir con el Funnel

    async def _publicar(self, nombre: str) -> None:
        """Dos permisos de la cuenta, cada uno con su enlace (se muestran como QR en el panel):
        1) `serve`: activa HTTPS en tu red (sin esto Funnel falla con «HTTPS must be enabled»).
        2) `funnel`: permite que se llegue desde internet. Cada orden espera sola a que aceptes."""
        destino = f"https+insecure://127.0.0.1:{self.puerto}"
        cod, texto = await self._seguir(["serve", "--bg", "--yes", destino], "habilitar",
                                        "Falta activar HTTPS en tu cuenta de Tailscale: escanea este código con el "
                                        "teléfono, pulsa «Enable» y VIERNES sigue solo.")
        if cod == -2:
            return
        if cod != 0:
            u = self._ultima(texto)
            self._fijo("error", ("Tailscale no pudo activar HTTPS: " + u)[:220] if u else "Tailscale no pudo activar HTTPS.")
            return
        self._fijo("iniciando", "Publicando VIERNES en internet…")
        cod, texto = await self._seguir(["funnel", "--bg", "--yes", destino],
                                        "habilitar", "Falta permitir el acceso desde internet en tu cuenta: escanea "
                                                     "este código con el teléfono, acepta y VIERNES sigue solo.")
        if cod == -2:
            return
        if cod == 0:
            self.fijo_url = f"https://{nombre}"
            self._fijo("activo")
            self._log(f"[TELEFONO] Acceso desde internet (dirección fija): {self.fijo_url}")
            try:
                (TS_ESTADO / ".jarvis_publicado").write_text(self.fijo_url, encoding="utf-8")
            except OSError:
                pass
            self._vigilar()
        elif self.fijo_estado != "apagado":
            self.fijo_url = ""
            u = self._ultima(texto)
            self._fijo("error", ("Tailscale no pudo publicar: " + u)[:220] if u else "Tailscale no pudo publicar VIERNES.")

    # ------------------------------------------------------------------ ¿se llega desde internet? (y reparación)
    def _vigilar(self) -> None:
        """Arranca (o reinicia) la comprobación periódica de la dirección pública."""
        if self._tarea_verif is not None and not self._tarea_verif.done():
            self._tarea_verif.cancel()
        self._tarea_verif = asyncio.create_task(self._vigilar_publico())

    def _verif(self, estado: str, detalle: str = "") -> None:
        self.fijo_verif = {"estado": estado, "detalle": detalle, "cuando": time.time()}
        self._al_cambiar()

    async def verificar_ahora(self) -> dict:
        """Botón «Probar de nuevo» del panel: comprobación inmediata (y reparación si hace falta)."""
        if self.fijo_estado != "activo" or not self.fijo_url:
            return {"ok": False, "error": "Aún no hay dirección de internet que probar."}
        self._reparaciones = 0
        self._vigilar()
        return {"ok": True}

    async def _vigilar_publico(self) -> None:
        """Comprueba la dirección pública al publicarla y luego cada 10 min, con el MISMO camino que el teléfono.

        - dns: Tailscale tarda a veces en publicar el nombre (y los teléfonos guardan el «no existe» un rato). Se
          reintenta cada 45 s hasta 20 min antes de darlo por fallo.
        - tls / reenvio / red / http: se repara solo, de menos a más: 1) rehacer el Funnel, 2) reiniciar nuestro
          tailscaled (Tailscale deja de usar el nodo como destino del Funnel si su sesión con el servidor se corta),
          3) actualizar Tailscale si hay una versión más nueva. Si nada sirve, el panel lo explica."""
        host = self.fijo_url.removeprefix("https://")
        inicio = time.monotonic()
        self._verif("verificando")
        try:
            while self.fijo_estado == "activo" and self.fijo_url.endswith(host):
                estado, detalle = await asyncio.to_thread(probar_publico, host, self._salud_id)
                if self.fijo_estado != "activo":
                    return
                if estado == "ok":
                    self._ultimo_fallo = None
                    if self.fijo_verif.get("estado") != "ok":
                        self._log(f"[TELEFONO] Comprobado desde internet: {self.fijo_url} responde.")
                    self._reparaciones = 0
                    self._verif("ok")
                    await asyncio.sleep(VERIF_CADA_S)
                    continue
                if (estado, detalle) != getattr(self, "_ultimo_fallo", None):
                    self._ultimo_fallo = (estado, detalle)
                    self._log(f"[TELEFONO] Desde internet NO se llega a {host}: {estado} · {detalle}")
                if estado == "dns" and time.monotonic() - inicio < VERIF_DNS_ESPERA_S:
                    self._verif("dns", detalle)
                    await asyncio.sleep(45)
                    continue
                self._verif(estado, detalle)
                if self._reparaciones < 3:
                    self._reparaciones += 1
                    self._verif("reparando", detalle)
                    await self._reparar(self._reparaciones)
                    return                       # la reparación vuelve a publicar y eso arranca otra vigilancia
                self._verif("fallo", detalle)
                await asyncio.sleep(300)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self._log(f"[TELEFONO] comprobación desde internet falló: {type(e).__name__}: {e}")

    async def _reparar(self, nivel: int) -> None:
        destino = f"https+insecure://127.0.0.1:{self.puerto}"
        if nivel == 1:
            self._log("[TELEFONO] Reparación 1/3: rehago el Funnel.")
            await self._ts("funnel", "--https=443", "off")
            cod, texto = await self._seguir(["funnel", "--bg", "--yes", destino], "habilitar",
                                            "Tailscale pide volver a permitir el acceso desde internet: acepta y "
                                            "VIERNES sigue solo.")
            if cod == 0:
                self._fijo("activo")
                self._vigilar()
            else:
                self.fijo_url = ""
                self._fijo("error", ("Tailscale no pudo publicar: " + self._ultima(texto))[:220])
            return
        if nivel == 2:
            self._log("[TELEFONO] Reparación 2/3: reinicio el motor de conexión.")
        else:
            nueva = await self._version_disponible()
            actual = await self._version_instalada()
            if not nueva or nueva == actual:
                self._log(f"[TELEFONO] Reparación 3/3: Tailscale {actual} ya es la última; reinicio otra vez.")
            else:
                self._log(f"[TELEFONO] Reparación 3/3: actualizo Tailscale {actual} → {nueva}.")
                await self._actualizar_tailscale()
                return
        self._matar_demonio()
        self.fijo_url = ""
        await self.fijo(True)

    def _matar_demonio(self) -> None:
        p, self._ts_proc = self._ts_proc, None
        if p is not None and p.returncode is None:
            try:
                p.kill()
            except Exception:
                pass
        try:
            import psutil
            mio = str(TS_BIN).lower()
            for q in psutil.process_iter(["name", "exe"]):
                if q.info["name"] == "tailscaled.exe" and mio in str(q.info["exe"] or "").lower():
                    q.kill()
                    q.wait(5)
        except Exception:
            pass

    async def _version_instalada(self) -> str:
        if not self._tailscale():
            return ""
        cod, out = await self._correr(self._tailscale(), "version", timeout=10)
        return out.strip().splitlines()[0].strip() if cod == 0 and out.strip() else ""

    @staticmethod
    async def _version_disponible() -> str:
        import urllib.request

        def _leer() -> str:
            info = json.loads(urllib.request.urlopen(TS_PAQUETES + "?mode=json", timeout=15).read())
            return str(info.get("Version") or "")
        try:
            return await asyncio.to_thread(_leer)
        except Exception:
            return ""

    async def _actualizar_tailscale(self) -> bool:
        """Cambia Tailscale por la versión actual y vuelve a publicar."""
        if not await self._cambiar_binarios():
            return False
        self.fijo_url = ""
        await self.fijo(True)
        return True

    async def _cambiar_binarios(self) -> bool:
        """Cambia los dos .exe por la versión actual. La cuenta y el Funnel (datos/tailscale/estado) se conservan."""
        self._matar_demonio()
        viejo = TS_DIR / "bin.anterior"
        shutil.rmtree(viejo, ignore_errors=True)
        try:
            if TS_BIN.exists():
                TS_BIN.rename(viejo)
        except OSError as e:
            self._log(f"[TELEFONO] no pude apartar el Tailscale viejo: {e}")
            return False
        if not await self._descargar():
            shutil.rmtree(TS_BIN, ignore_errors=True)
            try:
                viejo.rename(TS_BIN)              # se vuelve al que había
            except OSError:
                pass
            return False
        shutil.rmtree(viejo, ignore_errors=True)
        return True
