# -*- coding: utf-8 -*-
"""terminal_agent.py — Consola de operaciones de VIERNES.

Antes cada comando se ejecutaba a ciegas: `subprocess.run` con
CREATE_NO_WINDOW, salida capturada y nada que ver. Funcionaba, pero el usuario
no tenía forma de saber qué estaba pasando en su propia máquina, y los
programas que piden datos por teclado abrían una ventana distinta y desechable
cada vez.

Ahora hay UNA consola de PowerShell real, visible y persistente: la "Consola de
operaciones". VIERNES le pasa trabajos y la consola los ejecuta mostrando
cabecera, comando, salida en vivo, código de salida y duración. Se ve todo, en
el orden en que ocurre, y el historial queda a la vista.

Cómo funciona por dentro
------------------------
Se lanza un supervisor PowerShell (`_SUPERVISOR_PS1`) que vigila una carpeta de
cola en %TEMP%. Python deja ahí un `.cmd` con JSON (comando, directorio,
etiqueta); el supervisor lo ejecuta EN SU PROPIA consola —por eso los `input()`
y `Read-Host` funcionan sin inventar ventanas nuevas—, va escribiendo la salida
en un `.out` con AutoFlush y al terminar deja un `.done` con el código.
Python espera ese `.done` y devuelve la salida a VIERNES.

El escritor de la cola es atómico (se escribe `.tmp` y se renombra) para que el
supervisor nunca lea un trabajo a medias.

Si la consola no se puede abrir por lo que sea, se cae con elegancia al modo
headless de siempre: VIERNES sigue funcionando, solo que sin espectáculo.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

# ── Ajustes ────────────────────────────────────────────────────────────────
TITULO_CONSOLA = "JARVIS-HRZ  ·  Terminal"
MAX_SALIDA = 3000          # chars de salida que se devuelven al modelo
TIMEOUT_DEFECTO = 120
TIMEOUT_MAX = 600

# Segundos que la terminal sigue visible después del último trabajo, antes de
# cerrarse sola.
#
# No se cierra al instante a propósito: la ventana existe para que el usuario VEA
# lo que pasó en su máquina, y cerrarla en el mismo momento en que aparece el
# resultado la haría inútil. Tampoco se queda para siempre, que era la queja:
# antes solo se cerraba al apagar VIERNES y se iban acumulando en pantalla.
#
# El plazo se reinicia con cada trabajo nuevo, así que una tanda de comandos
# seguidos reutiliza la misma ventana y solo se cierra cuando de verdad se acabó
# el trabajo. Eso además evita el parpadeo de abrir y cerrar, que cuesta ~0,7s
# por ventana.
CIERRE_AUTOMATICO = 8.0

def _ruta_system_ops() -> Path:
    """Localiza system_ops.ps1 tanto en desarrollo como empaquetado.

    Al ir en un .exe de PyInstaller los recursos se extraen a sys._MEIPASS, y
    `__file__` de este módulo no siempre apunta ahí, así que se prueban las
    ubicaciones posibles en orden.
    """
    candidatas = [Path(__file__).resolve().parent / "system_ops.ps1"]
    base = getattr(sys, "_MEIPASS", None)
    if base:
        candidatas.insert(0, Path(base) / "actions" / "system_ops.ps1")
    if getattr(sys, "frozen", False):
        candidatas.append(Path(sys.executable).parent / "actions" / "system_ops.ps1")
    for c in candidatas:
        if c.exists():
            return c
    return candidatas[0]


# Ruta del módulo de operaciones de sistema (Bluetooth, red, energía...).
_SYSTEM_OPS = _ruta_system_ops()

_CREATE_NEW_CONSOLE = 0x00000010


def _popen_sin_parche():
    """Devuelve el Popen ORIGINAL, sin el parche de "consola invisible".

    main.py envuelve subprocess.Popen para añadir CREATE_NO_WINDOW a todos los
    hijos (así ningún proceso suelto abre una ventana negra). Aquí queremos justo
    lo contrario: una consola que se vea. main.py deja la clase original en
    `subprocess._JARVIS_ORIG_POPEN`; si no está, se recurre a la clase base.
    """
    original = getattr(subprocess, "_JARVIS_ORIG_POPEN", None)
    if original is not None:
        return original
    base = subprocess.Popen.__mro__
    if len(base) > 1 and base[1] is not object:
        return base[1]
    return subprocess.Popen


def _home() -> str:
    return os.environ.get("USERPROFILE") or os.path.expanduser("~")


def _expandir_rutas(command: str) -> str:
    """Convierte rutas tipo `~/Desktop/x.py` en rutas absolutas de Windows.

    Ni PowerShell ni CMD expanden `~` cuando aparece como ARGUMENTO de un
    programa (`python ~/Desktop/x.py`), así que el intérprete recibe la ruta
    literal y falla con "No such file or directory". Se reescribe antes de
    ejecutar. Si la ruta lleva espacios, se entrecomilla.
    """
    home = _home()

    def _absoluta(resto: str) -> str:
        return os.path.normpath(os.path.join(home, resto.replace("/", os.sep)))

    # 1) Rutas ya entrecomilladas: "~/mi carpeta/x.py" -> "C:\...\mi carpeta\x.py"
    command = re.sub(
        r"([\"'])~[/\\]([^\"']+)\1",
        lambda m: f'{m.group(1)}{_absoluta(m.group(2))}{m.group(1)}',
        command,
    )

    # 2) Sin comillas: ~/algo o ~\algo (no dentro de otra palabra).
    def _sub(m):
        ruta = _absoluta(m.group(1))
        return f'"{ruta}"' if " " in ruta else ruta

    return re.sub(r"(?<![\w\"'])~[/\\]([^\s\"']+)", _sub, command)


# ── Supervisor que corre DENTRO de la consola visible ──────────────────────
# Se guarda como .ps1 y se lanza una sola vez. Todo lo que se ve en la ventana
# lo dibuja este script: cabecera, prompts, salida en vivo y resumen.
_SUPERVISOR_PS1 = r"""
$ErrorActionPreference = 'Continue'
$ProgressPreference    = 'SilentlyContinue'
$ConfirmPreference     = 'None'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { $OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

$Cola = $env:JARVIS_QUEUE
$Host.UI.RawUI.WindowTitle = '__TITULO__'
# chcp 65001 además de OutputEncoding: sin cambiar la página de códigos de la
# consola, los caracteres de marco y los acentos salen como signos raros aunque
# .NET esté en UTF-8. Con las dos cosas la ventana se ve como debe.
try { $null = & chcp.com 65001 } catch {}
try {
    $Host.UI.RawUI.BackgroundColor = 'Black'
    $Host.UI.RawUI.ForegroundColor = 'Gray'
    # Ventana algo más ancha que la de Windows por defecto: las tablas de red y
    # dispositivos necesitan sitio para no romperse en dos líneas.
    $t = $Host.UI.RawUI.WindowSize
    if ($t.Width -lt 100) {
        $b = $Host.UI.RawUI.BufferSize
        $b.Width = 100; $b.Height = 3000
        $Host.UI.RawUI.BufferSize = $b
        $t.Width = 100; $t.Height = [Math]::Min(34, $Host.UI.RawUI.MaxWindowSize.Height)
        $Host.UI.RawUI.WindowSize = $t
    }
    Clear-Host
} catch {}

function Escribir($texto, $color) {
    try { Write-Host $texto -ForegroundColor $color } catch { Write-Host $texto }
}

# El ancho se mide DESPUÉS de redimensionar la ventana: si se calcula antes, el
# marco se dibuja con la medida vieja y se parte en dos líneas.
$ancho = 78
try { $ancho = [Math]::Max(60, [Math]::Min(112, $Host.UI.RawUI.WindowSize.Width - 2)) } catch {}

# ── Cabecera ────────────────────────────────────────────────────────────────
# Marco de trazo fino y bloque de identidad, en la línea de las terminales de
# agentes de IA: se lee de un vistazo qué es esto y sobre qué máquina actúa.
$borde = [string][char]0x2500          # ─
$esqTL = [string][char]0x256D          # ╭
$esqTR = [string][char]0x256E          # ╮
$esqBL = [string][char]0x2570          # ╰
$esqBR = [string][char]0x256F          # ╯
$vert  = [string][char]0x2502          # │
$punto = [string][char]0x25CF          # ●

function Marco-Fila($texto, $color, $n) {
    $limpio = if ($texto.Length -gt ($n - 2)) { $texto.Substring(0, $n - 2) } else { $texto }
    Escribir ("  $vert " + $limpio.PadRight($n - 2) + $vert) $color
}

$anchoMarco = [Math]::Min(64, $ancho - 4)
Escribir '' 'Gray'
Escribir ("  " + $esqTL + ($borde * $anchoMarco) + $esqTR) 'DarkCyan'
Marco-Fila "JARVIS-HRZ   Terminal de operaciones" 'Cyan' $anchoMarco
Marco-Fila "" 'Gray' $anchoMarco
Marco-Fila "Equipo    $env:COMPUTERNAME\$env:USERNAME" 'Gray' $anchoMarco
Marco-Fila "Shell     PowerShell $($PSVersionTable.PSVersion)" 'DarkGray' $anchoMarco
Marco-Fila ("Inicio    " + (Get-Date -Format 'dd/MM/yyyy  HH:mm:ss')) 'DarkGray' $anchoMarco
Escribir ("  " + $esqBL + ($borde * $anchoMarco) + $esqBR) 'DarkCyan'
Escribir '' 'Gray'
Escribir "  $punto listo $borde$borde a la espera de instrucciones de VIERNES" 'DarkGray'
Escribir '' 'Gray'

$n = 0
while ($true) {
    if ($env:JARVIS_CONSOLE_STOP -and (Test-Path $env:JARVIS_CONSOLE_STOP)) { break }

    $trabajos = @(Get-ChildItem -Path $Cola -Filter '*.job' -ErrorAction SilentlyContinue |
                  Sort-Object CreationTime)
    if ($trabajos.Count -eq 0) { Start-Sleep -Milliseconds 120; continue }

    foreach ($j in $trabajos) {
        $id = [IO.Path]::GetFileNameWithoutExtension($j.Name)
        try { $spec = Get-Content -Raw -Encoding UTF8 $j.FullName | ConvertFrom-Json }
        catch { Remove-Item $j.FullName -Force -ErrorAction SilentlyContinue; continue }
        Remove-Item $j.FullName -Force -ErrorAction SilentlyContinue

        $n++
        $etiqueta = if ($spec.label) { $spec.label } else { 'Comando' }
        $destino  = if ($spec.cwd) { $spec.cwd } else { (Get-Location).Path }

        # Bloque de trabajo: viñeta + título, ruta atenuada y el comando con un
        # prompt marcado. La idea es que se distinga de un golpe de vista qué pidió
        # VIERNES y qué respondió el sistema.
        Escribir '' 'Gray'
        Escribir ("  $punto $etiqueta") 'Cyan'
        Escribir ("  $vert  {0}   {1}" -f (Get-Date -Format 'HH:mm:ss'), $destino) 'DarkGray'
        Escribir ("  $vert  > " + $spec.command) 'Gray'
        Escribir '' 'Gray'

        $salida = Join-Path $Cola "$id.out"
        $reloj  = [Diagnostics.Stopwatch]::StartNew()
        $codigo = 0
        # StreamWriter con AutoFlush: la salida queda EN VIVO en el archivo que
        # lee Python, así un comando que agota el timeout deja igualmente su
        # salida parcial. (Tee-Object -Encoding no existe en PowerShell 5.)
        $utf8 = New-Object System.Text.UTF8Encoding($false)
        $sw = New-Object System.IO.StreamWriter($salida, $false, $utf8)
        $sw.AutoFlush = $true
        $erroresAntes = $Error.Count
        try {
            if ($spec.cwd) { Push-Location -LiteralPath $spec.cwd -ErrorAction Stop }
            $global:LASTEXITCODE = 0
            # Out-String -Stream evita que los objetos salgan truncados con '...'
            # cuando la tabla es más ancha que la ventana.
            # 6>&1 redirige el flujo de INFORMACIÓN (Write-Host) al pipeline.
            # Sin él, todo lo que un script escriba con Write-Host se ve en la
            # ventana pero NO se captura, y VIERNES recibía "sin salida" aunque la
            # pantalla estuviera llena de resultados.
            Invoke-Expression $spec.command 6>&1 2>&1 | Out-String -Stream | ForEach-Object {
                Write-Host $_
                $sw.WriteLine($_)
            }
            if ($LASTEXITCODE -ne $null -and $LASTEXITCODE -ne 0) {
                $codigo = $LASTEXITCODE
            } elseif ($Error.Count -gt $erroresAntes) {
                # Errores NO TERMINANTES: el cmdlet falla pero no lanza, así que
                # no entra en el catch y su mensaje tampoco sale por el pipeline.
                # Sin esto, un 'Get-Item ruta-inexistente' se reportaba como
                # éxito silencioso y VIERNES le decía al usuario que todo fue bien.
                $codigo = 1
                for ($i = $Error.Count - $erroresAntes - 1; $i -ge 0; $i--) {
                    $msg = $Error[$i].ToString()
                    Escribir "  ! $msg" 'Red'
                    try { $sw.WriteLine($msg) } catch {}
                }
            }
        } catch {
            $codigo = 1
            $msg = $_.Exception.Message
            Escribir "  ! $msg" 'Red'
            try { $sw.WriteLine($msg) } catch {}
        } finally {
            if ($spec.cwd) { Pop-Location -ErrorAction SilentlyContinue }
            try { $sw.Close(); $sw.Dispose() } catch {}
        }
        $reloj.Stop()
        if (-not (Test-Path $salida)) { New-Item -ItemType File -Path $salida -Force | Out-Null }

        $seg = [Math]::Round($reloj.Elapsed.TotalSeconds, 2)
        $tic = [string][char]0x2713   # ✓
        $cruz = [string][char]0x2717  # ✗
        Escribir '' 'Gray'
        if ($codigo -eq 0) {
            Escribir ("  $tic completado   $borde$borde  {0}s" -f $seg) 'Green'
        } else {
            Escribir ("  $cruz error (codigo {0})   $borde$borde  {1}s" -f $codigo, $seg) 'Red'
        }
        # Aviso de que la ventana se cierra sola. Sin esto desaparecería de golpe
        # y parecería un fallo; así se entiende que es lo previsto.
        if ($env:JARVIS_CIERRE_SEG) {
            Escribir ("  esta terminal se cierra en $env:JARVIS_CIERRE_SEG s si no llega mas trabajo") 'DarkGray'
        }
        Escribir '' 'Gray'

        # El testigo se escribe aparte y se RENOMBRA: Python vigila la aparición
        # de este archivo y, si lo pillara a medio escribir, leería un código
        # vacío y daría por bueno un comando que falló.
        $tmpDone = Join-Path $Cola "$id.donetmp"
        Set-Content -Path $tmpDone -Value $codigo -Encoding UTF8
        Move-Item -LiteralPath $tmpDone -Destination (Join-Path $Cola "$id.done") -Force
    }
}
"""


# ── Gestor de la consola visible ───────────────────────────────────────────
class _Consola:
    """Dueño de la ventana de PowerShell visible y de su cola de trabajos.

    Es un singleton perezoso: la ventana se abre en el primer comando y se
    reutiliza para todos los siguientes. Si el usuario la cierra a mano, el
    siguiente comando la vuelve a abrir sin más ceremonia.
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._cola: Path | None = None
        self._parada: Path | None = None
        self._script: Path | None = None
        self._fallida = False   # ya se intentó abrirla y no se pudo
        # Temporizador de cierre automático. Se guarda para poder CANCELARLO:
        # si llega otro comando antes de que salte, la ventana debe seguir
        # abierta y el plazo empezar de nuevo.
        self._timer: threading.Timer | None = None
        # Proceso de la ventana de confirmación (apagar / reiniciar / cerrar
        # sesión). Se guarda para poder MATARLO si el usuario cancela por voz:
        # mientras la cuenta corre, el apagado todavía no está registrado en
        # Windows, así que `shutdown /a` no tiene nada que anular. La única forma
        # de frenarlo es cerrar esa ventana.
        self._confirmacion: subprocess.Popen | None = None
        # Trabajos en curso. Mientras haya alguno, no se cierra nada: un proceso
        # largo o interactivo no puede quedarse sin su ventana a media faena.
        self._activos = 0

    # -- ciclo de vida ------------------------------------------------------
    @property
    def viva(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def asegurar(self) -> bool:
        """Abre la consola si hace falta. False si no se pudo (se irá headless)."""
        with self._lock:
            if self.viva:
                return True
            if self._fallida:
                return False
            try:
                self._abrir()
                return True
            except Exception as e:
                print(f"[TERMINAL] No se pudo abrir la consola visible: {e}")
                self._fallida = True
                return False

    def _abrir(self):
        base = Path(tempfile.gettempdir()) / f"jarvis_console_{os.getpid()}_{uuid.uuid4().hex[:6]}"
        base.mkdir(parents=True, exist_ok=True)
        self._cola = base
        self._parada = base / "STOP"
        self._script = base / "supervisor.ps1"
        self._script.write_text(
            _SUPERVISOR_PS1.replace("__TITULO__", TITULO_CONSOLA),
            encoding="utf-8-sig",   # BOM: PowerShell 5 así respeta los acentos
        )

        env = os.environ.copy()
        env["JARVIS_QUEUE"] = str(base)
        env["JARVIS_CONSOLE_STOP"] = str(self._parada)
        env["JARVIS_CIERRE_SEG"] = str(int(CIERRE_AUTOMATICO))
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"

        self._proc = _popen_sin_parche()(
            [
                "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(self._script),
            ],
            cwd=_home(),
            env=env,
            creationflags=_CREATE_NEW_CONSOLE,
            close_fds=True,
        )
        # Margen para que el supervisor pinte la cabecera y empiece a vigilar la
        # cola: si se encola antes, el primer trabajo se ejecutaría sin cabecera.
        time.sleep(0.65)
        print(f"[TERMINAL] Consola de operaciones abierta (PID {self._proc.pid}).")

    def cerrar(self):
        with self._lock:
            self._cancelar_timer()
            try:
                if self._parada:
                    self._parada.write_text("stop", encoding="utf-8")
                if self._proc and self._proc.poll() is None:
                    self._proc.terminate()
            except Exception:
                pass
            self._proc = None

    # -- cierre automático --------------------------------------------------
    def _cancelar_timer(self):
        """Anula el cierre pendiente, si hay uno."""
        if self._timer is not None:
            try:
                self._timer.cancel()
            except Exception:
                pass
            self._timer = None

    def programar_cierre(self, segundos: float | None = None):
        """Cierra la ventana sola dentro de 'segundos', si no llega más trabajo.

        Cada llamada reemplaza la anterior: mientras VIERNES siga mandando
        comandos, la cuenta se reinicia y la ventana no se va.

        El plazo se lee del módulo en cada llamada (no como valor por defecto del
        parámetro) para que ajustarlo en caliente tenga efecto de verdad.
        """
        if segundos is None:
            segundos = CIERRE_AUTOMATICO
        with self._lock:
            self._cancelar_timer()
            if not self.viva:
                return
            t = threading.Timer(segundos, self._cerrar_si_ocioso)
            t.daemon = True     # que no impida salir del programa
            self._timer = t
            t.start()

    def _cerrar_si_ocioso(self):
        """Cierra solo si no quedó nada pendiente ni trabajos en la cola."""
        with self._lock:
            self._timer = None
            if self._activos > 0:
                return
            # Puede haber un trabajo recién encolado que el supervisor aún no
            # empezó: cerrar ahora lo perdería.
            try:
                if self._cola and any(self._cola.glob("*.job")):
                    self.programar_cierre()
                    return
            except Exception:
                pass
            if self.viva:
                print("[TERMINAL] Sin trabajo pendiente: cierro la terminal.")
                self.cerrar()

    def mantener_abierta(self):
        """Cancela el cierre automático y deja la ventana fija.

        Para cuando el usuario dice "dejá la terminal abierta": si no, se cerraría
        a los pocos segundos y tendría que volver a pedirla.
        """
        with self._lock:
            self._cancelar_timer()
            return self.viva

    # -- ejecución ----------------------------------------------------------
    def lanzar_aparte(self, command: str, cwd: str | None, etiqueta: str,
                      limpio: bool = False, fijar: bool = False) -> bool:
        """Abre una ventana PROPIA para el trabajo y no espera nada.

        Los trabajos interactivos y los que no terminan solos (servidores,
        watchers) NO pueden ir a la cola: el supervisor es de un solo hilo y se
        quedaría esperando a que el usuario teclee, dejando en espera todo lo
        que VIERNES mande después. Con ventana propia, la consola de operaciones
        sigue atendiendo trabajos con normalidad.

        'limpio' quita la cabecera, el eco del comando y el -NoExit. Se usa en la
        confirmación de apagado: ahí la ventana ES la interfaz, y ver el comando
        de PowerShell por encima del aviso le quita toda la claridad. Además debe
        cerrarse sola al acabar, no quedarse abierta.

        'fijar' deja la ventana abierta sin cuenta atrás. Es para lo interactivo
        (el programa espera que el usuario teclee) y para lo que no termina solo
        (servidores, watchers): ahí cerrar la ventana mataría el proceso.
        """
        if limpio:
            guion = (
                "$ErrorActionPreference='Continue'; "
                "try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}; "
                "try { $null = & chcp.com 65001 } catch {}; "
                f"$Host.UI.RawUI.WindowTitle = '{TITULO_CONSOLA} — {_ps_literal(etiqueta)}'; "
                "try { $Host.UI.RawUI.BackgroundColor = 'Black'; Clear-Host } catch {}; "
                f"{command}"
            )
        elif fijar:
            # Interactivo o proceso largo: la ventana se queda: es donde el
            # usuario escribe o donde vive el servidor.
            guion = (
                "$ErrorActionPreference='Continue'; "
                "try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}; "
                f"$Host.UI.RawUI.WindowTitle = '{TITULO_CONSOLA} — {_ps_literal(etiqueta)}'; "
                "Write-Host ''; "
                f"Write-Host '  VIERNES  //  {_ps_literal(etiqueta)}' -ForegroundColor Cyan; "
                "Write-Host ('  ' + ('-' * 60)) -ForegroundColor DarkCyan; "
                "Write-Host '  PS> ' -NoNewline -ForegroundColor Green; "
                f"Write-Host '{_ps_literal(command)}' -ForegroundColor White; "
                "Write-Host ''; "
                f"{command}; "
                "Write-Host ''; "
                "Write-Host '  -- fin. Esta ventana queda abierta. --' -ForegroundColor DarkGray"
            )
        else:
            # Al terminar, la ventana se cierra sola tras una cuenta corta. Antes
            # llevaba -NoExit y se quedaba abierta para siempre: tras varios
            # comandos el escritorio acababa lleno de terminales muertas. Con la
            # cuenta atrás hay margen para leer el resultado, y cualquier tecla
            # la deja fija si el usuario quiere revisarla con calma.
            espera = int(CIERRE_AUTOMATICO)
            guion = (
                "$ErrorActionPreference='Continue'; "
                "try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}; "
                f"$Host.UI.RawUI.WindowTitle = '{TITULO_CONSOLA} — {_ps_literal(etiqueta)}'; "
                "Write-Host ''; "
                f"Write-Host '  VIERNES  //  {_ps_literal(etiqueta)}' -ForegroundColor Cyan; "
                "Write-Host ('  ' + ('-' * 60)) -ForegroundColor DarkCyan; "
                "Write-Host '  PS> ' -NoNewline -ForegroundColor Green; "
                f"Write-Host '{_ps_literal(command)}' -ForegroundColor White; "
                "Write-Host ''; "
                f"{command}; "
                "Write-Host ''; "
                f"$q={espera}; "
                "while ($q -gt 0) { "
                "  Write-Host (\"`r  -- fin. Se cierra en {0}s (cualquier tecla la deja abierta) --\" -f $q) "
                "    -NoNewline -ForegroundColor DarkGray; "
                "  $fijar=$false; "
                # 4 sondeos de 250 ms por segundo: la tecla responde al momento
                # y el número que se ve sigue bajando de uno en uno.
                "  for ($i=0; $i -lt 4; $i++) { "
                "    if ([Console]::KeyAvailable) { $null=[Console]::ReadKey($true); $fijar=$true; break } "
                "    Start-Sleep -Milliseconds 250 } "
                "  if ($fijar) { "
                "    Write-Host ''; "
                "    Write-Host '  -- ventana fijada. Cerrala cuando quieras. --' -ForegroundColor DarkGray; "
                "    Read-Host '  (enter para cerrar)' | Out-Null; "
                "    exit } "
                "  $q-- } "
            )
        try:
            proc = _popen_sin_parche()(
                [
                    "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                ]
                # -NoExit solo para las ventanas que deben quedarse: interactivas
                # y procesos largos. Las demás se cierran solas tras su cuenta.
                + (["-NoExit"] if fijar else [])
                + ["-Command", guion],
                cwd=cwd or _home(),
                creationflags=_CREATE_NEW_CONSOLE,
                close_fds=True,
            )
            if limpio:
                # Es la ventana de confirmación: se recuerda para poder abortarla
                # si el usuario cancela hablando en vez de pulsando la tecla.
                with self._lock:
                    self._confirmacion = proc
            return True
        except Exception as e:
            print(f"[TERMINAL] No se pudo abrir la ventana del trabajo: {e}")
            return False

    def abortar_confirmacion(self) -> bool:
        """Mata la ventana de cuenta atrás. True si había una corriendo.

        Es lo que hace de verdad "cancelá el apagado" cuando la cuenta todavía no
        llegó a cero: en ese momento el apagado no está registrado en Windows
        —`shutdown.exe` aún no se ejecutó—, así que `shutdown /a` no encuentra
        nada que anular y devuelve error. Matando el proceso, el shutdown nunca
        llega a lanzarse.
        """
        with self._lock:
            proc = self._confirmacion
            self._confirmacion = None
        if proc is None or proc.poll() is not None:
            return False
        try:
            proc.terminate()
            print("[TERMINAL] Confirmación abortada: la cuenta no llegó a cero.")
            return True
        except Exception:
            return False

    def ejecutar(self, command: str, cwd: str | None, etiqueta: str,
                 timeout: int, esperar: bool = True) -> tuple[bool, int, str]:
        """Encola un trabajo. Devuelve (ok_encolado, código, salida)."""
        with self._lock:
            # Llega trabajo: se anula cualquier cierre pendiente y se cuenta como
            # activo, para que el temporizador no cierre la ventana en medio.
            self._cancelar_timer()
            self._activos += 1
        resultado = None
        try:
            resultado = self._ejecutar(command, cwd, etiqueta, timeout, esperar)
            return resultado
        finally:
            with self._lock:
                self._activos = max(0, self._activos - 1)
                ocioso = self._activos == 0
            # Código -3 = se agotó el timeout pero el comando SIGUE corriendo en
            # la ventana. Cerrarla lo mataría, así que se deja abierta: es el
            # único sitio donde el usuario puede ver cómo va.
            sigue_corriendo = bool(resultado) and resultado[1] == -3
            if ocioso and not sigue_corriendo:
                self.programar_cierre()

    def _ejecutar(self, command: str, cwd: str | None, etiqueta: str,
                  timeout: int, esperar: bool = True) -> tuple[bool, int, str]:
        if not self.asegurar():
            return False, -1, ""

        jid = uuid.uuid4().hex[:12]
        cola = self._cola
        assert cola is not None
        spec = {"command": command, "cwd": cwd or "", "label": etiqueta}

        # Escritura atómica: el supervisor solo debe ver el .job ya completo.
        tmp = cola / f"{jid}.tmp"
        tmp.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cola / f"{jid}.job")

        if not esperar:
            return True, 0, ""

        done = cola / f"{jid}.done"
        out = cola / f"{jid}.out"
        limite = time.monotonic() + timeout
        while time.monotonic() < limite:
            if done.exists():
                codigo = _leer_codigo(done)
                salida = _leer(out)
                _limpiar(done, out)
                return True, codigo, salida
            if not self.viva:
                # El usuario cerró la ventana a mitad del trabajo.
                return True, -2, _leer(out)
            time.sleep(0.1)

        salida = _leer(out)
        _limpiar(out)
        return True, -3, salida


def _ps_literal(texto: str) -> str:
    """Escapa un texto para meterlo entre comillas simples de PowerShell.

    En PowerShell la comilla simple se escapa duplicándola. Sin esto, un comando
    con apóstrofos rompería el guion o permitiría inyectar código.
    """
    return (texto or "").replace("'", "''").replace("\r", " ").replace("\n", " ")


def _leer(p: Path) -> str:
    try:
        # utf-8-sig: PowerShell 5 escribe BOM con -Encoding UTF8, y ese \ufeff
        # inicial rompe tanto la lectura del código de salida como la primera
        # línea de la salida.
        return p.read_text(encoding="utf-8-sig", errors="replace").strip()
    except Exception:
        return ""


def _leer_codigo(done: Path) -> int:
    """Lee el código de salida del testigo, con reintentos.

    El supervisor renombra el archivo para que aparezca ya completo, pero Windows
    puede negar la lectura un instante mientras el renombrado se asienta. Sin los
    reintentos, un comando fallido se reportaría como exitoso.
    """
    for _ in range(20):
        texto = _leer(done)
        if texto:
            try:
                return int(texto.split()[0])
            except Exception:
                return -4
        time.sleep(0.02)
    # [AUDITORÍA] Sin código legible NO se asume éxito: antes devolvía 0 y un
    # comando fallido se le contaba al usuario como "ejecutado correctamente".
    return -4


def _limpiar(*rutas: Path):
    for r in rutas:
        try:
            r.unlink()
        except Exception:
            pass


_consola = _Consola()


def cerrar_consola():
    """Cierra la consola de operaciones. La llama main.py al apagar VIERNES."""
    _consola.cerrar()


def abortar_confirmacion() -> bool:
    """Cierra la ventana de cuenta atrás si hay una. La usa main.py al apagar."""
    return _consola.abortar_confirmacion()


# ── Reserva headless (si la consola visible no está disponible) ────────────
def _ejecutar_headless(command: str, shell_type: str, cwd, timeout: int) -> tuple[int, str, str]:
    """Ejecución sin ventana, capturando todo. Es el comportamiento antiguo."""
    if shell_type == "cmd":
        args = ["cmd", "/c", command]
    else:
        prelude = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$ProgressPreference='SilentlyContinue'; "
            "$ConfirmPreference='None'; "
        )
        args = [
            "powershell", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-InputFormat", "None",
            "-Command", prelude + command,
        ]

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    r = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=cwd,
        encoding="utf-8",
        errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW,
        env=env,
        stdin=subprocess.DEVNULL,   # evita bloqueos por input interactivo
    )
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def _recortar(texto: str) -> str:
    if len(texto) > MAX_SALIDA:
        return texto[:MAX_SALIDA] + "\n...[Salida truncada]"
    return texto


def _etiqueta(command: str, dada: str | None) -> str:
    """Título legible del trabajo para la cabecera de la consola."""
    if dada:
        return str(dada)[:70]
    limpio = " ".join(command.split())
    return (limpio[:67] + "...") if len(limpio) > 70 else limpio


# ── Operaciones de sistema con nombre ──────────────────────────────────────
# Catálogo de lo que se resuelve con system_ops.ps1 en vez de con un comando
# improvisado. Cada entrada: (acción del script, etiqueta, necesita objetivo).
_OPERACIONES: dict[str, tuple[str, str, bool]] = {
    "bluetooth_on":     ("bluetooth_on",    "Encendiendo el Bluetooth", False),
    "bluetooth_off":    ("bluetooth_off",   "Apagando el Bluetooth", False),
    "wifi_on":          ("wifi_on",         "Encendiendo el WiFi", False),
    "wifi_off":         ("wifi_off",        "Apagando el WiFi", False),
    "radios_estado":    ("radios_estado",   "Estado de las radios", False),
    "bluetooth_scan":   ("bluetooth_scan",  "Buscando dispositivos Bluetooth", False),
    "bluetooth_pair":   ("bluetooth_pair",  "Emparejando dispositivo Bluetooth", True),
    "bluetooth_unpair": ("bluetooth_unpair", "Desvinculando dispositivo Bluetooth", True),
    "red_scan":         ("red_scan",        "Rastreando la red local", False),
    "red_estado":       ("red_estado",      "Estado de la red", False),
    "puertos_scan":     ("puertos_scan",    "Escaneando puertos", True),
    "dispositivos":     ("dispositivos",    "Dispositivos del equipo", False),
    "info":             ("info",            "Resumen del equipo", False),
    "reiniciar":        ("reiniciar",       "Reiniciando el equipo", False),
    "apagar":           ("apagar",          "Apagando el equipo", False),
    "cancelar_apagado": ("cancelar_apagado", "Cancelando el apagado", False),
    "cerrar_sesion":    ("cerrar_sesion",   "Cerrando la sesión", False),
    "suspender":        ("suspender",       "Suspendiendo el equipo", False),
    "hibernar":         ("hibernar",        "Hibernando el equipo", False),
    "bloquear":         ("bloquear",        "Bloqueando el equipo", False),
}

# Operaciones que se atienden aquí mismo, sin PowerShell.
#
# 'cerrar_terminal' existe por un fallo real: no había forma de cerrar la ventana
# de la consola, así que al pedir "cerrá la terminal" el modelo elegía la entrada
# más parecida del catálogo —'cerrar_sesion'— y Windows cerraba la sesión del
# usuario de verdad. Teniendo la operación correcta con sus sinónimos, ya no hay
# ambigüedad que resolver a ojo.
_OPERACIONES_LOCALES = {
    "cerrar_terminal", "cerrar_consola", "close_terminal", "cerrar_cmd",
    "cerrar_powershell",
}

# La terminal se cierra sola unos segundos después de terminar. Con esto el
# usuario puede pedir que se quede fija para leer con calma.
_OPERACIONES_FIJAR = {"mantener_terminal", "dejar_terminal_abierta", "fijar_terminal"}

# Operaciones que interrumpen la sesión y por tanto muestran la cuenta regresiva
# cancelable. Necesitan ventana PROPIA: la consola compartida canaliza la salida
# por `Out-String -Stream`, que convierte cada refresco del contador en una línea
# nueva (saldrían 15 líneas en vez de un número bajando) y además no deja leer el
# teclado, así que ESC no podría cancelar nada.
_OPERACIONES_CONFIRMADAS = {"reiniciar", "apagar", "cerrar_sesion"}


def _comando_operacion(operacion: str, objetivo: str, valor: str) -> tuple[str, str]:
    """Traduce una operación con nombre a la llamada a system_ops.ps1.

    Devuelve (comando, etiqueta). Lanza ValueError si la operación no existe o
    le falta el objetivo.
    """
    clave = (operacion or "").strip().lower()
    if clave not in _OPERACIONES:
        disponibles = ", ".join(sorted(_OPERACIONES))
        raise ValueError(
            f"Operación desconocida: '{operacion}'. Disponibles: {disponibles}."
        )
    accion, etiqueta, necesita = _OPERACIONES[clave]
    if necesita and not (objetivo or "").strip():
        raise ValueError(
            f"La operación '{clave}' necesita un objetivo "
            "(el nombre del dispositivo o la IP)."
        )
    if not _SYSTEM_OPS.exists():
        raise ValueError(
            "No encuentro el módulo de operaciones de sistema (system_ops.ps1)."
        )

    partes = [f'& "{_SYSTEM_OPS}" -Accion {accion}']
    if objetivo:
        partes.append(f"-Objetivo '{_ps_literal(objetivo)}'")
    if valor:
        partes.append(f"-Valor '{_ps_literal(str(valor))}'")

    if objetivo:
        etiqueta = f"{etiqueta}: {objetivo}"
    return " ".join(partes), etiqueta


_PATRONES_PELIGROSOS = (
    (r"\b(remove-item|rm|ri|del|erase|rmdir|rd)\b[^|;&]*\s(-r\w*|/s\b|-fo\w*\s+-r)", "borra carpetas de forma recursiva"),
    (r"\b(remove-item|ri)\b[^|;&]*-recurse", "borra carpetas de forma recursiva"),
    (r"(?<!-)\bformat(\.com)?\s+[a-z]:|\bformat-volume\b", "formatea una unidad"),
    (r"\b(clear-disk|initialize-disk|remove-partition|diskpart)\b", "modifica discos o particiones"),
    (r"\b(reg(\.exe)?\s+delete|remove-itemproperty|remove-item\s+[^|;&]*hk(lm|cu):)", "borra claves del registro"),
    (r"\bbcdedit\b", "cambia el arranque de Windows"),
    (r"\bvssadmin\b.*\bdelete\b|\bwbadmin\b.*\bdelete\b", "borra copias de seguridad del sistema"),
    (r"\bcipher\b.*\s/w", "borra definitivamente el espacio libre"),
    (r"\bset-mppreference\b.*disable|\buninstall-windowsfeature\b|\bdisable-windowsoptionalfeature\b",
     "desactiva protecciones o componentes de Windows"),
    (r"\bset-executionpolicy\b\s+(unrestricted|bypass)", "desactiva la protección de scripts"),
    (r"(iwr|irm|invoke-webrequest|invoke-restmethod|curl|wget)\b[^|]*\|\s*(iex|invoke-expression)",
     "descarga y ejecuta código de internet"),
    (r"\bstop-computer\b|\brestart-computer\b|\bshutdown(\.exe)?\s+/[srp]", "apaga o reinicia el equipo"),
    (r"\bclear-recyclebin\b", "vacía la papelera"),
)


def _comando_peligroso(comando: str) -> str:
    """Motivo si `comando` es destructivo o irreversible; "" si no lo es."""
    import re as _re
    c = (comando or "").lower()
    for patron, motivo in _PATRONES_PELIGROSOS:
        if _re.search(patron, c):
            return motivo
    return ""


def terminal_agent(parameters: dict, player=None) -> str:
    """Ejecuta un comando o una operación de sistema en la terminal de VIERNES.

    Hay dos formas de usarlo:

      - `operation`: operaciones con nombre (bluetooth_on, red_scan, reiniciar...)
        que se resuelven con `system_ops.ps1`. Son cosas que no salen con un
        comando suelto porque hay que pasar por las APIs WinRT de Windows.
      - `command`: cualquier comando de PowerShell o CMD, sin restricciones.

    En ambos casos se ejecuta en una ventana de PowerShell VISIBLE y persistente,
    para que el usuario vea en directo lo que se hace en su máquina. Si esa
    consola no se puede abrir, se cae a ejecución silenciosa para no dejar la
    orden sin atender.

    Parámetros: command, operation, target, value, shell, timeout,
    working_directory, interactive, label, background, visible.
    """
    parameters = parameters or {}
    command = parameters.get("command", "")
    operacion = (parameters.get("operation") or "").strip()
    objetivo = (parameters.get("target") or "").strip()
    valor = parameters.get("value") or ""

    # Cerrar la terminal se resuelve aquí: es la ventana de VIERNES, no hay que
    # pedirle nada al sistema. Va ANTES del catálogo de PowerShell para que no
    # pueda confundirse nunca con 'cerrar_sesion'.
    op_norm = (operacion or "").strip().lower()
    if op_norm in _OPERACIONES_LOCALES:
        if not _consola.viva:
            return "La terminal de operaciones no está abierta."
        _consola.cerrar()
        return "Cerré la ventana de la terminal de operaciones."

    if op_norm in _OPERACIONES_FIJAR:
        if _consola.mantener_abierta():
            return "Listo, dejo la terminal abierta hasta que pidas cerrarla."
        return "La terminal no está abierta ahora mismo."

    # Cancelar un apagado tiene DOS casos y antes solo se atendía uno:
    #   a) la cuenta atrás aún corre -> hay que cerrar esa ventana, porque el
    #      shutdown todavía no se lanzó y `shutdown /a` no tiene qué anular.
    #   b) la cuenta ya terminó y Windows tiene el apagado programado -> ahí sí
    #      sirve `shutdown /a`.
    # Se prueba (a) primero: es el caso normal cuando el usuario reacciona rápido.
    if op_norm in ("cancelar_apagado", "cancelar_reinicio", "cancelar"):
        if _consola.abortar_confirmacion():
            return (
                "Cancelado. Cerré la cuenta regresiva y no se apaga ni se "
                "reinicia nada."
            )

    # Las operaciones con nombre tienen prioridad: si VIERNES pide "bluetooth_on"
    # se usa la ruta fiable en vez de un comando improvisado que quizá no funcione.
    if operacion:
        try:
            command, etiqueta_op = _comando_operacion(operacion, objetivo, str(valor))
        except ValueError as e:
            return str(e)
        parameters = dict(parameters)
        parameters.setdefault("label", etiqueta_op)

        # Apagar, reiniciar y cerrar sesión: ventana propia con la cuenta atrás.
        # 'background' para que Python no se quede esperando el resultado; el
        # usuario tiene que poder pulsar ESC sin que nada más lo bloquee.
        if operacion.strip().lower() in _OPERACIONES_CONFIRMADAS:
            espera = 15
            try:
                if str(valor).strip():
                    espera = max(10, min(int(float(str(valor).strip())), 600))
            except (TypeError, ValueError):
                espera = 15
            command, _ = _comando_operacion(operacion, objetivo, str(espera))
            if _consola.lanzar_aparte(command, None, etiqueta_op, limpio=True):
                return (
                    f"[NO_HABLAR] Abrí la confirmación en pantalla: cuenta regresiva "
                    f"de {espera} segundos. Decile al usuario, en una frase, que "
                    "puede cancelar con la tecla escape o confirmar ya con enter. "
                    "Nombrá las teclas como 'la tecla escape' y 'enter', con "
                    "palabras: si escribís las siglas se leen letra por letra."
                )
            return (
                "No pude abrir la ventana de confirmación, así que no ejecuté "
                "nada. Es una operación que cierra todos los programas: mejor no "
                "hacerla a ciegas."
            )
        # Los escaneos y el emparejamiento tardan: sin margen, el timeout salta
        # antes de que Windows termine de responder.
        if not parameters.get("timeout"):
            lentas = ("scan", "pair", "red_", "puertos")
            parameters["timeout"] = 180 if any(x in operacion for x in lentas) else 90

    shell_type = str(parameters.get("shell", "powershell")).lower()
    try:
        _t = int(float(str(parameters.get("timeout") or TIMEOUT_DEFECTO).lower().rstrip("s ")))
    except (TypeError, ValueError):
        _t = TIMEOUT_DEFECTO   # "30s", "dos minutos"... antes reventaba con ValueError
    timeout_sec = max(10, min(_t, TIMEOUT_MAX))
    working_dir = parameters.get("working_directory") or None
    interactive = bool(parameters.get("interactive", False))
    background = bool(parameters.get("background", False))
    etiqueta = _etiqueta(command, parameters.get("label"))
    # visible=False solo para sondeos internos que no aportan nada al usuario.
    visible = parameters.get("visible", True)
    visible = bool(visible) and shell_type != "cmd"

    if not command:
        return (
            "No se proporcionó ningún comando. Pasá 'command' con el comando a "
            "ejecutar, o 'operation' con una operación del sistema "
            f"({', '.join(sorted(_OPERACIONES))})."
        )

    command = _expandir_rutas(command)

    # [AUDITORÍA] Salvaguarda para comandos libres irreversibles. El supervisor
    # corre con $ConfirmPreference='None', así que PowerShell no preguntaría
    # nada: un "Remove-Item -Recurse" mal interpretado borraba sin vuelta atrás.
    # Las operaciones con nombre (apagar/reiniciar…) ya tienen su propia cuenta
    # regresiva y no pasan por aquí.
    if not operacion and not parameters.get("confirm"):
        peligro = _comando_peligroso(command)
        if peligro:
            return (
                f"[CONFIRMAR] Ese comando {peligro} y no se puede deshacer:\n  {command[:300]}\n"
                "No lo ejecuté. Explícale al usuario en una frase qué va a pasar y pregúntale "
                "si está seguro. Solo si dice que sí, vuelve a llamar con confirm=true."
            )

    if working_dir and not os.path.isdir(working_dir):
        return f"El directorio de trabajo no existe: {working_dir}"

    # ── Interactivo o de fondo: ventana propia ─────────────────────────────
    # No van a la cola compartida: bloquearían todos los comandos siguientes.
    if visible and (interactive or background):
        # fijar: estas ventanas no pueden cerrarse solas. La interactiva espera
        # que el usuario teclee, y la de fondo aloja un proceso que sigue vivo.
        if _consola.lanzar_aparte(command, working_dir, etiqueta, fijar=True):
            if interactive:
                return (
                    "Abrí una ventana de terminal y lancé el programa ahí. Como "
                    "pide datos por teclado, el usuario debe escribirlos en esa "
                    "ventana; queda abierta hasta que él la cierre."
                )
            return (
                f"Lancé '{etiqueta}' en su propia ventana de terminal. Sigue "
                "corriendo ahí y se puede ver su avance en directo."
            )

    # ── Camino principal: consola de operaciones compartida ────────────────
    if visible:
        try:
            ok, codigo, salida = _consola.ejecutar(
                command, working_dir, etiqueta, timeout_sec, esperar=True
            )
        except Exception as e:
            print(f"[TERMINAL] Fallo en la consola visible: {e}")
            ok, codigo, salida = False, -1, ""

        if ok:
            if codigo == 0:
                if salida:
                    return f"Comando ejecutado en la consola de operaciones:\n{_recortar(salida)}"
                return "Comando ejecutado en la consola de operaciones (sin salida)."
            if codigo == -2:
                return (
                    "La consola de operaciones se cerró antes de terminar el comando."
                    + (f"\nSalida parcial:\n{_recortar(salida)}" if salida else "")
                )
            if codigo == -3:
                return (
                    f"El comando superó los {timeout_sec}s. Sigue corriendo en la "
                    "consola de operaciones, ahí se puede ver su avance."
                    + (f"\nSalida parcial:\n{_recortar(salida)}" if salida else "")
                )
            return (
                f"El comando terminó con código {codigo}:\n"
                f"{_recortar(salida) if salida else '(sin salida)'}"
            )

    # ── Reserva: sin ventana ───────────────────────────────────────────────
    try:
        codigo, out, err = _ejecutar_headless(command, shell_type, working_dir, timeout_sec)
    except subprocess.TimeoutExpired:
        return f"Error: El comando excedió el timeout de {timeout_sec} segundos y fue terminado."
    except FileNotFoundError:
        return f"Error: No se encontró el ejecutable para shell '{shell_type}'."
    except Exception as e:
        return f"Excepción ejecutando terminal: {str(e)}"

    if codigo == 0:
        return f"Comando ejecutado exitosamente:\n{_recortar(out)}" if out else \
               "Comando ejecutado exitosamente (sin salida)."

    partes = []
    if err:
        partes.append(f"STDERR:\n{err}")
    if out:
        partes.append(f"STDOUT:\n{out}")
    return f"El comando finalizó con código {codigo}:\n" + (_recortar("\n".join(partes)) or "(sin salida de error)")
