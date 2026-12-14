<#
    instalar.ps1 — Instala VIERNES desde el codigo fuente.

    POR QUE EXISTE, SI YA HAY UN INSTALADOR
    ---------------------------------------
    Windows 11 trae activado "Smart App Control" (Control de aplicaciones), que
    bloquea cualquier ejecutable sin firma digital con el error 4551. Firmar
    cuesta cientos de dolares al ano, y desactivar esa proteccion es
    IRREVERSIBLE sin reinstalar Windows: no se le puede pedir eso a nadie.

    Instalando desde el codigo no hay nada que bloquear, porque quien ejecuta es
    python.exe, que viene firmado por la Python Software Foundation.

    QUE HACE
      1. Comprueba Python 3.11+ (y lo instala con winget si falta).
      2. Clona el repositorio, o lo actualiza si ya estaba.
      3. Instala las dependencias en un entorno virtual propio, para no tocar
         el Python del sistema ni pelearse con otros proyectos.
      4. Crea accesos directos en el escritorio y en el menu inicio, con el
         icono, que abren la app SIN consola.

    Es idempotente: se puede volver a ejecutar para actualizar.

    USO
        .\instalar.ps1                       # instala en Documentos\VIERNES
        .\instalar.ps1 -Destino "D:\apps"    # o donde quieras
#>
param(
    [string]$Destino = "$env:USERPROFILE\Documents",
    [switch]$SinAccesos
)

$ErrorActionPreference = "Stop"
$REPO = "https://github.com/CyberBoss2077/jarvis-hrz.git"
$CARPETA = Join-Path $Destino "VIERNES"

function Paso($t) { Write-Host "`n>> $t" -ForegroundColor Cyan }
function Bien($t) { Write-Host "   OK  $t" -ForegroundColor Green }
function Mal($t)  { Write-Host "   --  $t" -ForegroundColor Red }

# ---- 1. Python ----
Paso "Buscando Python 3.11 o superior"
function Buscar-Python {
    foreach ($cmd in @("py -3.13", "py -3.12", "py -3.11", "python")) {
        $partes = $cmd.Split(" ")
        try {
            $v = & $partes[0] $partes[1..99] -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and $v) {
                $n = [version]$v
                # 3.14+ aun no tiene paquetes precompilados de aec-audio-processing.
                if ($n -ge [version]"3.11" -and $n -lt [version]"3.14") { return $cmd }
            }
        } catch { }
    }
    return $null
}
$python = Buscar-Python
if (-not $python) {
    Mal "No hay Python 3.11+. Lo instalo con winget (puede tardar un par de minutos)."
    winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
    # winget no actualiza el PATH de esta sesion: se relee del registro.
    $env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path","User")
    $python = Buscar-Python
    if (-not $python) {
        Mal "Sigue sin encontrarse. Cierra esta ventana, abre otra y vuelve a ejecutar el script."
        exit 1
    }
}
Bien "$python"

# ---- 2. Git y el codigo ----
Paso "Descargando el codigo"
$hayGit = $null -ne (Get-Command git -ErrorAction SilentlyContinue)
if (-not $hayGit) {
    Mal "No hay git. Lo instalo con winget."
    winget install -e --id Git.Git --accept-source-agreements --accept-package-agreements
    $env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path","User")
}
if (Test-Path (Join-Path $CARPETA ".git")) {
    git -C $CARPETA pull --ff-only
    Bien "Actualizado en $CARPETA"
} else {
    New-Item -ItemType Directory -Force -Path $Destino | Out-Null
    git clone --depth 1 $REPO $CARPETA
    Bien "Clonado en $CARPETA"
}

# ---- 3. Dependencias, en un entorno propio ----
Paso "Instalando dependencias (la primera vez tarda varios minutos)"
$venv = Join-Path $CARPETA ".venv"
# Un .venv hecho con un Python no compatible (p. ej. 3.15) se rehace.
$vpy = Join-Path $venv "Scripts\python.exe"
if (Test-Path $vpy) {
    $vv = & $vpy -c "import sys;print('%d.%d'%sys.version_info[:2])" 2>$null
    if (-not $vv -or [version]$vv -lt [version]"3.11" -or [version]$vv -ge [version]"3.14") {
        Mal "El entorno .venv usa Python $vv; lo rehago con $python."
        Remove-Item -Recurse -Force $venv
    }
}
if (-not (Test-Path $vpy)) {
    $p = $python.Split(" ")
    & $p[0] $p[1..99] -m venv $venv
}
$py  = Join-Path $venv "Scripts\python.exe"
$pyw = Join-Path $venv "Scripts\pythonw.exe"
& $py -m pip install --upgrade pip --quiet
& $py -m pip install -r (Join-Path $CARPETA "requirements.txt") --quiet
if ($LASTEXITCODE -ne 0) { Mal "Fallo la instalacion de dependencias."; exit 1 }
Bien "Listas"

# ---- 4. Accesos directos ----
# Apuntan a pythonw.exe (Python sin consola): al abrirlos no aparece ninguna
# ventana negra, igual que con un .exe normal.
if (-not $SinAccesos) {
    Paso "Creando accesos directos"
    # Nombre propio para los accesos: Windows guarda en caché el ícono por ruta y no vería el cambio.
    $icono = Join-Path $CARPETA "nucleo_jarvis\assets\img\viernes.ico"
    $shell = New-Object -ComObject WScript.Shell
    # GetFolderPath da el escritorio real aunque OneDrive lo haya movido.
    foreach ($sitio in @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))) {
        if (-not (Test-Path $sitio)) { continue }
        $lnk = $shell.CreateShortcut((Join-Path $sitio "VIERNES.lnk"))
        $lnk.TargetPath       = $pyw
        $lnk.Arguments        = '"' + (Join-Path $CARPETA "main.py") + '"'
        $lnk.WorkingDirectory = $CARPETA
        $lnk.IconLocation     = $icono
        $lnk.Description      = "VIERNES - asistente de voz"
        $lnk.Save()
        Bien (Split-Path $sitio -Leaf)
    }
}

Write-Host "`nListo." -ForegroundColor Green
Write-Host "Abre VIERNES con el acceso directo del escritorio."
Write-Host "La primera vez te pedira una clave de Gemini (gratis): https://aistudio.google.com/apikey"
Write-Host "`nPara actualizar mas adelante, vuelve a ejecutar este mismo script."
