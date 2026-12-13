"""system_monitor.py — Métricas del equipo para VIERNES.

[AUDITORÍA] Antes ignoraba `action` y siempre devolvía "CPU | RAM | Battery",
incluso para `kill` (el modelo creía haber cerrado el proceso). Además la
primera lectura de CPU daba siempre 0 % (cpu_percent con interval=None).
Acciones: cpu | ram | disk | network | gpu | temperature | battery | uptime |
processes | kill | report.
"""
from __future__ import annotations

import os
import time

import psutil

# Procesos que JAMÁS se cierran por voz: tumbarlos cuelga o reinicia Windows.
_PROTEGIDOS = {
    "system", "system idle process", "registry", "smss.exe", "csrss.exe", "wininit.exe",
    "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe", "dwm.exe", "explorer.exe",
    "fontdrvhost.exe", "memory compression", "secure system", "lsaiso.exe", "sihost.exe",
    "ctfmon.exe", "audiodg.exe", "msmpeng.exe",
}


def _gb(n: float) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


def _cpu() -> str:
    uso = psutil.cpu_percent(interval=0.4)
    nucleos = psutil.cpu_count(logical=True) or 0
    frec = ""
    try:
        f = psutil.cpu_freq()
        if f and f.current:
            frec = f", {f.current / 1000:.2f} GHz"
    except Exception:
        pass
    return f"CPU al {uso:.0f}% ({nucleos} hilos{frec})."


def _ram() -> str:
    m = psutil.virtual_memory()
    return f"RAM al {m.percent:.0f}%: {_gb(m.used)} usados de {_gb(m.total)}, {_gb(m.available)} libres."


def _disk() -> str:
    partes = []
    for p in psutil.disk_partitions(all=False):
        if "cdrom" in (p.opts or "") or not p.fstype:
            continue
        try:
            u = psutil.disk_usage(p.mountpoint)
        except Exception:
            continue
        partes.append(f"{p.device.rstrip(os.sep)} {u.percent:.0f}% usado ({_gb(u.free)} libres de {_gb(u.total)})")
    return "Discos: " + "; ".join(partes) + "." if partes else "No pude leer los discos."


def _network() -> str:
    a = psutil.net_io_counters()
    time.sleep(1.0)
    b = psutil.net_io_counters()
    baja = (b.bytes_recv - a.bytes_recv) / 1024
    sube = (b.bytes_sent - a.bytes_sent) / 1024
    return (f"Red: bajando {baja:.0f} KB/s, subiendo {sube:.0f} KB/s. "
            f"Total desde el arranque: {_gb(b.bytes_recv)} recibidos, {_gb(b.bytes_sent)} enviados.")


def _battery() -> str:
    try:
        b = psutil.sensors_battery()
    except Exception:
        b = None
    if not b:
        return "Este equipo no tiene batería (o Windows no la informa)."
    estado = "conectado a la corriente" if b.power_plugged else "con batería"
    resto = ""
    if not b.power_plugged and b.secsleft not in (psutil.POWER_TIME_UNKNOWN, psutil.POWER_TIME_UNLIMITED):
        h, m = divmod(int(b.secsleft) // 60, 60)
        resto = f", quedan unas {h} h {m} min"
    return f"Batería al {b.percent:.0f}% ({estado}{resto})."


def _uptime() -> str:
    seg = int(time.time() - psutil.boot_time())
    d, r = divmod(seg, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    return f"Encendido desde hace {d} d {h} h {m} min." if d else f"Encendido desde hace {h} h {m} min."


def _temperature() -> str:
    lector = getattr(psutil, "sensors_temperatures", None)
    if lector:
        try:
            datos = lector() or {}
            vals = [t.current for lista in datos.values() for t in lista if t.current]
            if vals:
                return f"Temperatura máxima de los sensores: {max(vals):.0f} °C."
        except Exception:
            pass
    # Windows: zona térmica ACPI (no todos los equipos la exponen).
    try:
        import subprocess
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature "
             "-ErrorAction Stop | Select-Object -First 1).CurrentTemperature"],
            capture_output=True, text=True, timeout=8, creationflags=0x08000000,
        )
        v = float((r.stdout or "").strip().splitlines()[0])
        return f"Temperatura de la zona térmica: {v / 10 - 273.15:.0f} °C."
    except Exception:
        return ("Windows no expone la temperatura de este equipo sin permisos de administrador "
                "o sin una herramienta del fabricante (p. ej. HWiNFO).")


def _gpu() -> str:
    try:
        import subprocess
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=6, creationflags=0x08000000,
        )
        if r.returncode == 0 and r.stdout.strip():
            n, u, mu, mt, t = [x.strip() for x in r.stdout.strip().splitlines()[0].split(",")]
            return f"GPU {n}: {u}% de uso, {mu}/{mt} MB de memoria, {t} °C."
    except Exception:
        pass
    return "Solo puedo leer el uso de GPU en tarjetas NVIDIA con nvidia-smi instalado."


def _processes(sort_by: str, count: int) -> str:
    por_ram = str(sort_by).lower().startswith(("ram", "mem"))
    procs = list(psutil.process_iter(["pid", "name", "memory_info"]))
    for p in procs:
        try:
            p.cpu_percent(None)
        except Exception:
            pass
    time.sleep(0.5)
    filas = []
    for p in procs:
        if p.info.get("pid") in (0, 4):   # "System Idle Process" y "System"
            continue
        try:
            cpu = p.cpu_percent(None) / (psutil.cpu_count() or 1)
            ram = (p.info.get("memory_info").rss if p.info.get("memory_info") else 0)
            filas.append((p.info.get("name") or "?", p.info.get("pid"), cpu, ram))
        except Exception:
            continue
    filas.sort(key=lambda f: f[3] if por_ram else f[2], reverse=True)
    lineas = [f"Procesos que más {'memoria' if por_ram else 'CPU'} usan:"]
    for nombre, pid, cpu, ram in filas[:count]:
        lineas.append(f"  {nombre} (PID {pid}): CPU {cpu:.1f}%, RAM {ram / 1024 ** 2:.0f} MB")
    return "\n".join(lineas)


def _kill(nombre: str) -> str:
    nombre = str(nombre or "").strip()
    if not nombre:
        return "Dime qué proceso quieres cerrar (nombre o PID)."
    propio = os.getpid()
    objetivos = []
    for p in psutil.process_iter(["pid", "name"]):
        pn = (p.info.get("name") or "").lower()
        if (nombre.isdigit() and p.info.get("pid") == int(nombre)) or \
                pn == nombre.lower() or pn == nombre.lower() + ".exe":
            objetivos.append(p)
    if not objetivos:
        return f"No encontré ningún proceso llamado '{nombre}'. No cerré nada."
    cerrados, rechazados = 0, []
    for p in objetivos:
        pn = (p.info.get("name") or "").lower()
        if pn in _PROTEGIDOS or p.info.get("pid") in (propio, 0, 4):
            rechazados.append(pn)
            continue
        try:
            p.terminate()
            cerrados += 1
        except Exception as e:
            rechazados.append(f"{pn} ({e})")
    if not cerrados:
        return (f"No cerré nada: {', '.join(sorted(set(rechazados)))} es un proceso del "
                "sistema o de VIERNES y cerrarlo podría colgar el equipo.")
    gone, alive = psutil.wait_procs(
        [p for p in objetivos if (p.info.get("name") or "").lower() not in _PROTEGIDOS
         and p.info.get("pid") not in (propio, 0, 4)], timeout=3)
    msg = f"Cerré {len(gone)} proceso(s) '{nombre}'."
    if alive:
        msg += f" {len(alive)} no respondieron a tiempo."
    if rechazados:
        msg += f" No toqué: {', '.join(sorted(set(rechazados)))}."
    return msg


def system_monitor(parameters: dict = None, player=None) -> str:
    """Punto de entrada de la herramienta."""
    parameters = parameters or {}
    accion = str(parameters.get("action") or "report").lower().strip()
    try:
        count = max(1, min(int(parameters.get("count") or 10), 25))
    except (TypeError, ValueError):
        count = 10
    try:
        tabla = {
            "cpu": _cpu, "ram": _ram, "memory": _ram, "disk": _disk, "disco": _disk,
            "network": _network, "red": _network, "gpu": _gpu, "temperature": _temperature,
            "temperatura": _temperature, "battery": _battery, "bateria": _battery,
            "uptime": _uptime,
        }
        if accion in tabla:
            res = tabla[accion]()
        elif accion in ("processes", "procesos", "top"):
            res = _processes(parameters.get("sort_by") or "cpu", count)
        elif accion in ("kill", "cerrar", "matar"):
            res = _kill(parameters.get("name") or parameters.get("pid") or "")
        else:
            res = " ".join([_cpu(), _ram(), _disk(), _battery(), _uptime()])
        if player:
            try:
                player.write_log(f"💻 {res[:200]}")
            except Exception:
                pass
        return res
    except Exception as e:
        return f"No pude leer las métricas del sistema: {e}"
