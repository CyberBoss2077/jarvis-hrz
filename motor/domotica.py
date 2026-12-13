"""domotica.py — Enchufes e interruptores CozyLife controlados por la red local (sin nube, sin cuenta).

Protocolo LOCAL de CozyLife (el mismo que usa la integración oficial `cozylife/hass_cozylife_local_pull`):
  - Descubrimiento: UDP broadcast al puerto 6095 con {"cmd":0,"pv":0,"sn":..,"msg":{}}; cada equipo contesta su did/ip/pid.
  - Control: TCP al puerto 5555, mensajes JSON terminados en "\\r\\n".
      info     cmd 0  -> {"did","pid","mac","ip",...}
      consulta cmd 2  {"attr":[0]}            -> {"data":{"1":0|255, ...}}
      orden    cmd 3  {"attr":[1],"data":{"1":255}}   (255 = encendido, 0 = apagado)

Los equipos se guardan en config/dispositivos.json (ignorado por git):
  {"dispositivos": [{"nombre": "enchufe 1", "did": "...", "ip": "192.168.1.3", "pid": "...", "mac": "...", "dtp": "02"}]}
Si el router le cambia la IP a un enchufe, se redescubre solo por su `did`.
"""
from __future__ import annotations

import json
import select
import socket
import threading
import time
import unicodedata
from pathlib import Path
from typing import Callable, Optional

from .config import RAIZ

RUTA = RAIZ / "config" / "dispositivos.json"
PUERTO_TCP = 5555
PUERTO_UDP = 6095
ENCENDIDO = 255
TODOS = {"todos", "todas", "todo", "all", "todos los enchufes", "todas las luces", "todos los dispositivos"}

DECLARACION = {
    "name": "domotica",
    "description": (
        "Controla los enchufes/interruptores inteligentes de la casa (CozyLife) por la red local. "
        "Úsala SIEMPRE que pidan encender, apagar o consultar un enchufe, una luz o un aparato conectado a uno. "
        "Nunca digas que lo hiciste sin el resultado de esta herramienta. "
        "action: encender | apagar | alternar | estado | listar | buscar (busca equipos nuevos en la red) | renombrar."
    ),
    "parameters": {"type": "OBJECT", "properties": {
        "action": {"type": "STRING", "description": "encender | apagar | alternar | estado | listar | buscar | renombrar"},
        "dispositivo": {"type": "STRING", "description": "nombre del equipo o del sitio (p. ej. «sala») tal como lo dijo el "
                                                         "usuario, o «todos». Si solo hay uno, puede omitirse."},
        "nuevo_nombre": {"type": "STRING", "description": "solo para renombrar"},
    }, "required": ["action"]},
}


def _norm(s: str) -> str:
    s = "".join(c for c in unicodedata.normalize("NFD", (s or "").lower()) if unicodedata.category(c) != "Mn")
    return " ".join(s.replace("_", " ").split())


def _paquete(cmd: int, msg: dict) -> bytes:
    sn = str(int(time.time() * 1000))
    return (json.dumps({"pv": 0, "cmd": cmd, "sn": sn, "msg": msg}, separators=(",", ":")) + "\r\n").encode()


def _hablar_tcp(ip: str, cmd: int, msg: dict, timeout: float = 3.0) -> dict:
    """Una conexión, una orden, la respuesta a ESA orden (descarta reportes cmd 10 que el equipo mande en medio)."""
    with socket.create_connection((ip, PUERTO_TCP), timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall(_paquete(cmd, msg))
        buf = b""
        limite = time.monotonic() + timeout
        while time.monotonic() < limite:
            while b"\r\n" in buf:
                linea, buf = buf.split(b"\r\n", 1)
                try:
                    r = json.loads(linea)
                except ValueError:
                    continue
                if r.get("cmd") == cmd:
                    return r
            trozo = s.recv(2048)
            if not trozo:
                break
            buf += trozo
            if len(buf) > 65536:
                break
    raise TimeoutError("el equipo no respondió")


def _ips_locales() -> list[str]:
    try:
        ips = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        ips = []
    return [ip for ip in dict.fromkeys(ips) if not ip.startswith("127.")]


def descubrir(espera_s: float = 2.0) -> list[dict]:
    """Broadcast UDP: devuelve [{did, ip, pid, mac, dtp}, ...] de los CozyLife que contesten en la red local.

    En Windows un broadcast sin enlazar sale por UN adaptador cualquiera (medido: el de VirtualBox, 192.168.56.1), así que
    se emite desde cada IP local, a su subred (/24) y a 255.255.255.255."""
    vistos: dict[str, dict] = {}
    pkt = json.dumps({"cmd": 0, "pv": 0, "sn": str(int(time.time() * 1000)), "msg": {}}, separators=(",", ":")).encode()
    socks = []
    for ip in _ips_locales() or [""]:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.bind((ip, 0))
            s.setblocking(False)
            destinos = ["255.255.255.255"] + ([ip.rsplit(".", 1)[0] + ".255"] if ip else [])
            for _ in range(2):
                for dst in destinos:
                    try:
                        s.sendto(pkt, (dst, PUERTO_UDP))
                    except OSError:
                        pass
            socks.append(s)
        except OSError:
            s.close()
    try:
        fin = time.monotonic() + espera_s
        while socks and time.monotonic() < fin:
            listos, _, _ = select.select(socks, [], [], 0.2)
            for s in listos:
                try:
                    datos, addr = s.recvfrom(2048)
                    m = json.loads(datos).get("msg") or {}
                except (OSError, ValueError, AttributeError):
                    continue
                did = m.get("did")
                if did:
                    vistos[did] = {"did": did, "ip": m.get("ip") or addr[0], "pid": m.get("pid", ""),
                                   "mac": m.get("mac", ""), "dtp": m.get("dtp", "")}
    finally:
        for s in socks:
            s.close()
    return list(vistos.values())


TIPOS = {"enchufe": "Enchufe", "interruptor": "Interruptor", "luz": "Luz", "otro": "Otro"}


def tipo_detectado(attrs: list) -> str:
    """Por lo que el equipo reporta: las luces CozyLife exponen temperatura/brillo/color (3, 4, 5); los enchufes, solo 1 y 2."""
    a = {int(x) for x in (attrs or []) if str(x).isdigit()}
    return "luz" if a & {3, 4, 5} else "enchufe"


def info_ip(ip: str, timeout: float = 2.0) -> dict:
    """Pregunta directamente a una IP si es un CozyLife (cmd 0). Para agregar a mano cuando el broadcast no llega."""
    m = (_hablar_tcp(ip, 0, {}, timeout).get("msg") or {})
    if not m.get("did"):
        raise ValueError("no parece un equipo CozyLife")
    return {"did": m["did"], "ip": m.get("ip") or ip, "pid": m.get("pid", ""), "mac": m.get("mac", ""), "dtp": m.get("dtp", ""),
            "sv": m.get("sv", ""), "rssi": m.get("rssi")}


class Domotica:
    def __init__(self, log: Callable[[str], None] = print, ruta: Path = RUTA, al_cambiar: Optional[Callable[[], None]] = None):
        self._log = log
        self._ruta = ruta
        self._lock = threading.Lock()
        self.al_cambiar = al_cambiar            # avisa a la interfaz (panel de Domótica) cuando algo cambia por voz
        self.dispositivos: list[dict] = self._leer()
        self._encontrados: dict[str, dict] = {}  # última búsqueda del panel (did -> info), para «Agregar»

    def _avisar(self) -> None:
        if self.al_cambiar is not None:
            try:
                self.al_cambiar()
            except Exception:
                pass

    # ------------------------------------------------------------------ archivo
    def _leer(self) -> list[dict]:
        try:
            d = json.loads(self._ruta.read_text(encoding="utf-8-sig"))
            return [x for x in (d.get("dispositivos") or []) if isinstance(x, dict) and x.get("ip")]
        except FileNotFoundError:
            return []
        except Exception as e:
            self._log(f"[DOMOTICA] dispositivos.json ilegible ({type(e).__name__}); empiezo sin equipos.")
            return []

    def _guardar(self) -> None:
        """Escritura atómica con copia .bak, conservando las demás claves del archivo."""
        actual: dict = {}
        try:
            actual = json.loads(self._ruta.read_text(encoding="utf-8-sig"))
        except Exception:
            actual = {}
        actual["dispositivos"] = self.dispositivos
        self._ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._ruta.with_suffix(".tmp")
        tmp.write_text(json.dumps(actual, ensure_ascii=False, indent=2), encoding="utf-8")
        if self._ruta.exists():
            self._ruta.with_suffix(".json.bak").write_bytes(self._ruta.read_bytes())
        tmp.replace(self._ruta)

    # ------------------------------------------------------------------ elegir equipos
    def _elegir(self, nombre: str) -> list[dict]:
        n = _norm(nombre)
        if not self.dispositivos:
            return []
        if not n:
            return self.dispositivos if len(self.dispositivos) == 1 else []
        if n in TODOS:
            return list(self.dispositivos)
        exactos = [d for d in self.dispositivos if _norm(d.get("nombre", "")) == n]
        if exactos:
            return exactos
        # «apaga la sala», «todo lo del cuarto»: por sitio (se guarda desde el panel de Domótica).
        sin_art = " ".join(p for p in n.split() if p not in ("el", "la", "los", "las", "del", "de", "todo", "lo", "en"))
        por_sitio = [d for d in self.dispositivos if d.get("sitio") and _norm(d["sitio"]) in (n, sin_art)]
        if por_sitio:
            return por_sitio
        parciales = [d for d in self.dispositivos if n in _norm(d.get("nombre", "")) or _norm(d.get("nombre", "")) in n]
        if parciales:
            return parciales
        # «el enchufe», «la lámpara»… con un solo equipo no hay duda.
        return self.dispositivos if len(self.dispositivos) == 1 else []

    def _nombres(self) -> str:
        return ", ".join(d.get("nombre", "?") + (f" ({d['sitio']})" if d.get("sitio") else "")
                         for d in self.dispositivos) or "ninguno"

    # ------------------------------------------------------------------ red
    def _orden(self, d: dict, cmd: int, msg: dict) -> dict:
        """Habla con el equipo; si no contesta en su IP guardada, lo busca por `did` (DHCP pudo cambiarle la IP)."""
        try:
            return _hablar_tcp(d["ip"], cmd, msg)
        except OSError:
            nuevo = next((x for x in descubrir(1.5) if x["did"] == d.get("did")), None)
            if not nuevo or nuevo["ip"] == d["ip"]:
                raise
            self._log(f"[DOMOTICA] {d.get('nombre')} cambió de IP: {d['ip']} -> {nuevo['ip']}")
            d["ip"] = nuevo["ip"]
            self._guardar()
            return _hablar_tcp(d["ip"], cmd, msg)

    def _estado(self, d: dict) -> Optional[bool]:
        r = self._orden(d, 2, {"attr": [0]})
        v = ((r.get("msg") or {}).get("data") or {}).get("1")
        return None if v is None else int(v) != 0

    def _poner(self, d: dict, encender: bool) -> bool:
        r = self._orden(d, 3, {"attr": [1], "data": {"1": ENCENDIDO if encender else 0}})
        if r.get("res", 0) != 0:
            raise RuntimeError(f"el equipo rechazó la orden (res={r.get('res')})")
        return encender

    # ------------------------------------------------------------------ acciones
    def buscar(self) -> str:
        encontrados = descubrir(2.5)
        if not encontrados:
            return ("No encontré equipos CozyLife en la red. Deben estar enchufados, configurados en la app CozyLife y en "
                    "la misma red WiFi que este PC.")
        conocidos = {d.get("did"): d for d in self.dispositivos}
        nuevos, movidos = [], []
        for e in encontrados:
            d = conocidos.get(e["did"])
            if d is None:
                e = {"nombre": self._nombre_libre("enchufe"), "tipo": "enchufe", "sitio": "", **e}
                self.dispositivos.append(e)
                nuevos.append(e["nombre"])
            elif d.get("ip") != e["ip"]:
                d["ip"] = e["ip"]
                movidos.append(d.get("nombre", "?"))
        if nuevos or movidos:
            self._guardar()
        partes = [f"Encontré {len(encontrados)} equipo(s) en la red."]
        if nuevos:
            partes.append(f"Nuevos guardados como: {', '.join(nuevos)}. El usuario puede renombrarlos (action=renombrar).")
        if movidos:
            partes.append(f"IP actualizada: {', '.join(movidos)}.")
        partes.append(f"Equipos: {self._nombres()}.")
        return " ".join(partes)

    def renombrar(self, nombre: str, nuevo: str) -> str:
        nuevo = " ".join((nuevo or "").split())[:40]
        if not nuevo:
            return "Falta el nuevo nombre."
        elegidos = self._elegir(nombre)
        if len(elegidos) != 1:
            return f"Dime cuál renombrar. Equipos: {self._nombres()}."
        viejo = elegidos[0].get("nombre", "?")
        elegidos[0]["nombre"] = nuevo
        self._guardar()
        return f"Listo: «{viejo}» ahora se llama «{nuevo}»."

    # ------------------------------------------------------------------ panel lateral (motor/interfaz_v3.py)
    def _por_did(self, did: str) -> Optional[dict]:
        return next((d for d in self.dispositivos if d.get("did") == str(did)), None)

    def _nombre_libre(self, tipo: str) -> str:
        base = TIPOS.get(tipo, "Enchufe").lower()
        usados = {_norm(d.get("nombre", "")) for d in self.dispositivos}
        i = 1
        while f"{base} {i}" in usados:
            i += 1
        return f"{base} {i}"

    @staticmethod
    def _publico(d: dict) -> dict:
        return {"did": d.get("did", ""), "nombre": d.get("nombre", ""), "ip": d.get("ip", ""), "mac": d.get("mac", ""),
                "pid": d.get("pid", ""), "tipo": d.get("tipo") or "enchufe", "sitio": d.get("sitio", "")}

    def panel_listar(self) -> dict:
        """Equipos guardados con su estado real, consultados EN PARALELO (uno apagado no frena a los demás)."""
        with self._lock:
            copia = [dict(d) for d in self.dispositivos]
        estados: dict[str, dict] = {}

        def _uno(d: dict) -> None:
            try:
                r = _hablar_tcp(d["ip"], 2, {"attr": [0]}, timeout=2.0)
                m = r.get("msg") or {}
                v = (m.get("data") or {}).get("1")
                estados[d["did"]] = {"en_linea": True, "encendido": None if v is None else int(v) != 0,
                                     "detectado": tipo_detectado(m.get("attr") or [])}
            except Exception:
                estados[d["did"]] = {"en_linea": False, "encendido": None}
        hilos = [threading.Thread(target=_uno, args=(d,), daemon=True) for d in copia if d.get("did")]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(3.0)
        return {"dispositivos": [{**self._publico(d), **estados.get(d.get("did"), {"en_linea": False, "encendido": None})}
                                 for d in copia],
                "tipos": TIPOS}

    def panel_buscar(self) -> dict:
        encontrados = descubrir(2.5)
        movidos = False
        with self._lock:
            self._encontrados = {e["did"]: e for e in encontrados}
            for e in encontrados:              # de paso, corrige la IP de los guardados que cambiaron
                d = self._por_did(e["did"])
                if d is not None and d.get("ip") != e["ip"]:
                    d["ip"] = e["ip"]
                    movidos = True
            if movidos:
                self._guardar()
            lista = [{**e, "guardado": self._por_did(e["did"]) is not None,
                      "nombre": (self._por_did(e["did"]) or {}).get("nombre", "")} for e in encontrados]
        return {"encontrados": lista}

    def panel_agregar(self, did: str = "", ip: str = "", nombre: str = "", tipo: str = "enchufe", sitio: str = "") -> dict:
        """Agrega uno de la última búsqueda (por `did`) o uno a mano por su IP."""
        ip = (ip or "").strip()
        if did and did in self._encontrados:
            info = dict(self._encontrados[did])
        elif ip:
            try:
                info = info_ip(ip)
            except (OSError, ValueError):
                raise ValueError(f"No hay ningún equipo CozyLife respondiendo en {ip}. Revisa la IP en tu router o usa «Buscar en la red».")
        else:
            raise ValueError("Busca los equipos de la red o escribe la IP del enchufe.")
        with self._lock:
            if self._por_did(info["did"]) is not None:
                raise ValueError(f"Ese equipo ya está guardado como «{self._por_did(info['did']).get('nombre')}».")
            tipo = tipo if tipo in TIPOS else "enchufe"
            nombre = " ".join((nombre or "").split())[:40] or self._nombre_libre(tipo)
            d = {"nombre": nombre, "tipo": tipo, "sitio": " ".join((sitio or "").split())[:40],
                 **{k: info.get(k, "") for k in ("did", "ip", "pid", "mac", "dtp")}}
            self.dispositivos.append(d)
            self._guardar()
        self._log(f"[DOMOTICA] agregado «{nombre}» ({d['ip']}) desde el panel.")
        return self._publico(d)

    def panel_editar(self, did: str, nombre: Optional[str] = None, tipo: Optional[str] = None, sitio: Optional[str] = None) -> dict:
        with self._lock:
            d = self._por_did(did)
            if d is None:
                raise ValueError("Ese equipo ya no está guardado.")
            if nombre is not None:
                n = " ".join(str(nombre).split())[:40]
                if not n:
                    raise ValueError("El nombre no puede quedar vacío.")
                if any(_norm(x.get("nombre", "")) == _norm(n) and x is not d for x in self.dispositivos):
                    raise ValueError(f"Ya hay otro equipo llamado «{n}».")
                d["nombre"] = n
            if tipo is not None:
                d["tipo"] = tipo if tipo in TIPOS else "otro"
            if sitio is not None:
                d["sitio"] = " ".join(str(sitio).split())[:40]
            self._guardar()
            return self._publico(d)

    def panel_borrar(self, did: str) -> bool:
        """Solo lo quita de VIERNES: el enchufe sigue en la app CozyLife."""
        with self._lock:
            d = self._por_did(did)
            if d is None:
                return False
            self.dispositivos.remove(d)
            self._guardar()
        self._log(f"[DOMOTICA] eliminado «{d.get('nombre')}» desde el panel.")
        return True

    def panel_poner(self, did: str, encender: bool) -> bool:
        with self._lock:
            d = self._por_did(did)
            if d is None:
                raise ValueError("Ese equipo ya no está guardado.")
            return self._poner(d, bool(encender))

    def herramienta(self, args: dict) -> str:
        try:
            return self._herramienta(args)
        finally:
            if _norm(str(args.get("action") or "")) not in ("estado", "listar"):
                self._avisar()

    def _herramienta(self, args: dict) -> str:
        accion = _norm(str(args.get("action") or ""))
        nombre = str(args.get("dispositivo") or "")
        with self._lock:
            if accion == "buscar":
                return self.buscar()
            if accion == "renombrar":
                return self.renombrar(nombre, str(args.get("nuevo_nombre") or ""))
            if not self.dispositivos:
                return "No hay enchufes guardados todavía. Llama a domotica con action=buscar para encontrarlos en la red."
            if accion == "listar":
                return f"Equipos guardados: {self._nombres()}."
            if accion not in ("encender", "apagar", "alternar", "estado"):
                return "[ERROR] action debe ser encender, apagar, alternar, estado, listar, buscar o renombrar."
            elegidos = self._elegir(nombre if accion != "estado" or nombre else "todos")
            if not elegidos:
                return f"No sé cuál es «{nombre}». Equipos: {self._nombres()}. Pregúntale al usuario cuál."
            lineas = []
            for d in elegidos:
                n = d.get("nombre", "?")
                try:
                    if accion == "estado":
                        e = self._estado(d)
                        lineas.append(f"{n}: {'encendido' if e else 'apagado' if e is not None else 'desconocido'}")
                    else:
                        quiero = accion == "encender" or (accion == "alternar" and not self._estado(d))
                        self._poner(d, quiero)
                        lineas.append(f"{n}: {'encendido' if quiero else 'apagado'}")
                except Exception as ex:
                    lineas.append(f"{n}: [ERROR] no responde ({type(ex).__name__}). ¿Está enchufado y con WiFi?")
            return "; ".join(lineas) + "."
