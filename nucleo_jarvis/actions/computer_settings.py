"""computer_settings.py — Clean Win32/system settings controls."""
import os
import sys


def _get_volume_control():
    """Get the system volume endpoint using pycaw's new API."""
    from comtypes import CoInitialize
    from pycaw.pycaw import AudioUtilities
    CoInitialize()
    speakers = AudioUtilities.GetSpeakers()
    ep = getattr(speakers, "EndpointVolume", None)
    if ep is not None:
        return ep
    # pycaw antiguo: el endpoint se activa a mano.
    from ctypes import cast, POINTER
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import IAudioEndpointVolume
    interface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


def _porcentaje(valor) -> int | None:
    """'50', '50%', 50.0, 'al 30 por ciento' -> entero 0-100; None si no hay número."""
    import re
    m = re.search(r"\d+(?:[.,]\d+)?", str(valor if valor is not None else ""))
    if not m:
        return None
    return max(0, min(100, int(round(float(m.group(0).replace(",", "."))))))


def computer_settings(parameters: dict, response=None, player=None) -> str:
    """Adjust system settings like volume, brightness, or active window states."""
    action = parameters.get("action", "").lower()
    value = parameters.get("value", "")

    if action in ("volume", "set_volume", "adjust_volume", "volumen"):
        try:
            value = str(value if value is not None else "")
            target = _porcentaje(value)
            if target is not None and not any(w in value.lower() for w in ("up", "down", "subir", "bajar", "sube", "baja")):
                vol = _get_volume_control()
                vol.SetMasterVolumeLevelScalar(target / 100.0, None)
                if target > 0:
                    try:
                        vol.SetMute(0, None)
                    except Exception:
                        pass
                msg = f"Volumen ajustado al {target}%."
            else:
                import pyautogui
                if "up" in value.lower() or "subir" in value.lower() or "sube" in value.lower():
                    pyautogui.press("volumeup", presses=5)
                    msg = "Volume increased."
                elif "down" in value.lower() or "bajar" in value.lower() or "baja" in value.lower():
                    pyautogui.press("volumedown", presses=5)
                    msg = "Volume decreased."
                elif "mute" in value.lower() or "silenciar" in value.lower():
                    pyautogui.press("volumemute")
                    msg = "Volume muted."
                else:
                    msg = f"Unrecognized volume value: {value}"
            if player:
                player.write_log(f"🔊 {msg}")
            return msg
        except Exception as e:
            return f"Failed to adjust volume: {e}"

    elif action in ("get_volume",):
        try:
            vol = _get_volume_control()
            current = int(vol.GetMasterVolumeLevelScalar() * 100)
            muted = vol.GetMute()
            status = f"Volume: {current}%" + (" (muted)" if muted else "")
            return status
        except Exception as e:
            return f"Failed to get volume: {e}"

    elif action in ("mute", "unmute", "toggle_mute"):
        try:
            vol = _get_volume_control()
            current_mute = vol.GetMute()
            if action == "unmute":
                vol.SetMute(0, None)
                msg = "Volume unmuted."
            elif action == "mute":
                vol.SetMute(1, None)
                msg = "Volume muted."
            else:
                vol.SetMute(0 if current_mute else 1, None)
                msg = "Volume mute toggled."
            if player:
                player.write_log(f"🔇 {msg}")
            return msg
        except Exception as e:
            return f"Failed to toggle mute: {e}"

    elif action in ("minimize", "window_minimize"):
        try:
            import pygetwindow as gw
            window = gw.getActiveWindow()
            if window:
                window.minimize()
                return "Active window minimized."
            return "No active window found."
        except Exception as e:
            return f"Failed to minimize window: {e}"

    elif action in ("maximize", "window_maximize"):
        try:
            import pygetwindow as gw
            window = gw.getActiveWindow()
            if window:
                window.maximize()
                return "Active window maximized."
            return "No active window found."
        except Exception as e:
            return f"Failed to maximize window: {e}"

    elif action in ("empty_trash", "empty_recycle_bin", "vaciar_papelera", "vaciar papelera"):
        return _empty_recycle_bin(player)

    elif action in ("clean_temp", "clean_temporal", "limpiar_temporales"):
        return _clean_temp(player)

    elif action in ("disk_usage", "disk_space", "espacio_disco"):
        return _disk_usage(value)

    return f"Settings action '{action}' is not supported yet, sir."


def _empty_recycle_bin(player=None) -> str:
    """Vacía la papelera de reciclaje de forma no interactiva (API de Windows)."""
    try:
        import ctypes
        # SHEmptyRecycleBin: no confirm (1) | no progress UI (2) | no sound (4) = 7
        SHERB_NOCONFIRMATION = 0x00000001
        SHERB_NOPROGRESSUI = 0x00000002
        SHERB_NOSOUND = 0x00000004
        flags = SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND
        # None como path = todas las unidades
        res = ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, flags)
        # 0 = OK ; ciertos códigos indican "ya está vacía"
        already_empty = (-2147418113, 0x8000FFFF, -2144927744, 0x80270000)
        if res == 0:
            msg = "Papelera de reciclaje vaciada."
        elif res in already_empty:
            msg = "La papelera ya estaba vacía."
        else:
            # Antes cualquier código de error se reportaba como "vaciada".
            return f"No pude vaciar la papelera (código {res & 0xFFFFFFFF:#010x})."
        if player:
            player.write_log(f"🗑️ {msg}")
        return msg
    except Exception as e:
        return f"No pude vaciar la papelera: {e}"


def _clean_temp(player=None) -> str:
    """Borra archivos temporales del usuario (carpeta TEMP)."""
    import shutil
    temp = os.environ.get("TEMP") or os.environ.get("TMP")
    if not temp or not os.path.isdir(temp):
        return "No encontré la carpeta de temporales."
    import time as _time

    def _tam(ruta: str) -> int:
        total = 0
        for r, _, fs in os.walk(ruta):
            for f in fs:
                try:
                    total += os.path.getsize(os.path.join(r, f))
                except OSError:
                    pass
        return total

    # [AUDITORÍA] Antes se borraba TODO %TEMP%, incluida la cola de la consola
    # de VIERNES (jarvis_console_*) y, en la versión empaquetada, su propia
    # carpeta _MEI* en uso. Además se contaba como "liberado" lo que no se
    # pudo borrar. Ahora se protegen esos elementos, solo se toca lo que tiene
    # más de 24 h y se mide lo que de verdad desapareció.
    propio = os.path.normcase(getattr(sys, "_MEIPASS", "") or "")
    limite = _time.time() - 24 * 3600
    borrados, liberado, errores = 0, 0, 0
    for entry in os.listdir(temp):
        full = os.path.join(temp, entry)
        baja = entry.lower()
        if baja.startswith(("viernes", "jarvis", "_mei")) or (propio and os.path.normcase(full) == propio):
            continue
        try:
            if os.path.getmtime(full) > limite:
                continue
            if os.path.isfile(full) or os.path.islink(full):
                tam = os.path.getsize(full)
                os.remove(full)
                liberado += tam
                borrados += 1
            elif os.path.isdir(full):
                antes = _tam(full)
                shutil.rmtree(full, ignore_errors=True)
                despues = _tam(full) if os.path.exists(full) else 0
                liberado += max(0, antes - despues)
                if not os.path.exists(full):
                    borrados += 1
                else:
                    errores += 1
        except Exception:
            errores += 1  # archivos en uso, se saltan
    mb = liberado / (1024 * 1024)
    msg = f"Temporales limpiados: {borrados} elementos, ~{mb:.0f} MB liberados."
    if errores:
        msg += f" ({errores} en uso, omitidos)"
    if player:
        player.write_log(f"🧹 {msg}")
    return msg


def _disk_usage(drive: str = "") -> str:
    """Informa el espacio en disco."""
    import shutil
    target = drive or os.environ.get("SystemDrive", "C:") + os.sep
    if not target.endswith(os.sep):
        target += os.sep
    try:
        u = shutil.disk_usage(target)
        g = 1024 ** 3
        pct = (u.used / u.total * 100) if u.total else 0
        return (f"Disco {target} — total {u.total/g:.0f} GB, "
                f"usado {u.used/g:.0f} GB ({pct:.0f}%), libre {u.free/g:.0f} GB.")
    except Exception as e:
        return f"No pude leer el disco {target}: {e}"
