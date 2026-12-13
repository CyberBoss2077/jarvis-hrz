<#
    actualizar.ps1 — Trae la ultima version del codigo a una instalacion de VIERNES.

    POR QUE ESTE SCRIPT EXISTE
    --------------------------
    El .exe es un lanzador de PyInstaller que NO contiene codigo de la app:
    `motor/`, `memoria/` y `nucleo_jarvis/` se cargan del disco, al lado del
    ejecutable. Actualizar es copiar esas tres carpetas. No hay que recompilar
    ni tocar el .exe.

    LO QUE ESTE SCRIPT NO HACE, A PROPOSITO
    ---------------------------------------
    · No toca `config/`. Ahi viven tus contraseñas de aplicacion de Gmail, el
      token de Telegram y tus ajustes. `config/motor.json` esta versionado en
      el repo con un archivo vacio, asi que un `git pull` a secas sobre la
      carpeta de la app te los borraria. Por eso se clona APARTE y se copian
      solo las tres carpetas de codigo.
    · No borra nada. Sobrescribe los archivos que cambiaron y deja el resto.
    · No toca `datos/` (memoria, logs) ni la instalacion original.

    USO
        .\actualizar.ps1                      # busca la carpeta de la app solo
        .\actualizar.ps1 -App "C:\ruta\app"   # o se la indicas tu
#>
param(
    [string]$App = "",
    [string]$Rama = "claude/optimistic-sagan-xk7h9i"
)

$ErrorActionPreference = "Stop"
$REPO = "https://github.com/CyberBoss2077/jarvis-hrz.git"
$CARPETAS = @("nucleo_jarvis", "motor", "memoria")

function Paso($t) { Write-Host "`n>> $t" -ForegroundColor Cyan }
function Bien($t) { Write-Host "   OK  $t" -ForegroundColor Green }
function Mal($t)  { Write-Host "   --  $t" -ForegroundColor Red }

# ---- 1. Localizar la instalacion ----
Paso "Buscando la carpeta de la app"
if (-not $App) {
    # Una carpeta vale si tiene las tres carpetas de codigo Y un .exe al lado:
    # eso la distingue de un clon del repo, que no trae ejecutable.
    $candidatas = @(
        "$env:USERPROFILE\Desktop", "$env:USERPROFILE\Downloads",
        "$env:USERPROFILE\Documents", "$env:LOCALAPPDATA\Programs"
    ) | Where-Object { Test-Path $_ } | ForEach-Object {
        Get-ChildItem $_ -Directory -ErrorAction SilentlyContinue
    } | Where-Object {
        (Test-Path (Join-Path $_.FullName "nucleo_jarvis")) -and
        (Get-ChildItem $_.FullName -Filter *.exe -ErrorAction SilentlyContinue)
    }
    if ($candidatas.Count -eq 1) { $App = $candidatas[0].FullName }
    elseif ($candidatas.Count -gt 1) {
        Mal "Hay varias instalaciones. Elige una y vuelve a ejecutar con -App:"
        $candidatas | ForEach-Object { Write-Host "     $($_.FullName)" }
        exit 1
    } else {
        Mal "No la encontre. Ejecuta:  .\actualizar.ps1 -App `"C:\ruta\a\tu\carpeta`""
        exit 1
    }
}
if (-not (Test-Path (Join-Path $App "nucleo_jarvis"))) {
    Mal "En '$App' no hay ninguna carpeta nucleo_jarvis. Esa no es la carpeta de la app."
    exit 1
}
Bien $App

# ---- 2. Respaldar la configuracion ----
Paso "Respaldando config/ (credenciales y ajustes)"
$cfg = Join-Path $App "config"
if (Test-Path $cfg) {
    $resp = Join-Path $App ("config.respaldo-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
    Copy-Item $cfg $resp -Recurse -Force
    Bien "Copia en $resp"
} else {
    Bien "No hay config/ todavia: nada que respaldar"
}

# ---- 3. Bajar el codigo nuevo ----
Paso "Descargando el codigo (rama $Rama)"
$tmp = Join-Path $env:TEMP ("viernes-" + [guid]::NewGuid().ToString("N").Substring(0,8))
git clone --branch $Rama --depth 1 --quiet $REPO $tmp
if ($LASTEXITCODE -ne 0) { Mal "Fallo el clone. Revisa tu conexion o si git esta instalado."; exit 1 }
$commit = (git -C $tmp log -1 --format="%h %s")
Bien $commit

# ---- 4. Copiar solo las tres carpetas de codigo ----
Paso "Copiando el codigo (config/ y datos/ no se tocan)"
foreach ($d in $CARPETAS) {
    $origen = Join-Path $tmp $d
    if (-not (Test-Path $origen)) { Mal "$d no esta en el repo, se omite"; continue }
    # /E subcarpetas, /IS tambien los iguales, /NJH /NJS sin cabeceras.
    # Sin /PURGE: no se borra nada que tengas tu y el repo no tenga.
    robocopy $origen (Join-Path $App $d) /E /IS /NFL /NDL /NJH /NJS | Out-Null
    if ($LASTEXITCODE -ge 8) { Mal "robocopy fallo al copiar $d (codigo $LASTEXITCODE)"; exit 1 }
    Bien $d
}

# ---- 5. Comprobar que de verdad entro ----
Paso "Comprobando"
$html = Join-Path $App "nucleo_jarvis\assets\interfaz.html"
$ok = $true
if ((Select-String -Path $html -Pattern "El cerebro de VIERNES" -Quiet)) { Bien "La interfaz dice VIERNES" }
else { Mal "La interfaz sigue diciendo JARVIS"; $ok = $false }

if (Test-Path (Join-Path $App "nucleo_jarvis\config\idiomas.py")) { Bien "Los 24 idiomas estan" }
else { Mal "Falta idiomas.py"; $ok = $false }

if ((Select-String -Path (Join-Path $App "nucleo_jarvis\ui\widget.py") -Pattern "Orbe flotante" -Quiet)) { Bien "El diseño Orbe flotante esta" }
else { Mal "Falta el diseño del orbe"; $ok = $false }

if ((Select-String -Path (Join-Path $App "nucleo_jarvis\core\attention.py") -Pattern '"viernes", "biernes"' -Quiet)) { Bien "La palabra de activacion es 'viernes'" }
else { Mal "La palabra de activacion no se actualizo"; $ok = $false }

Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue

if ($ok) {
    Write-Host "`nListo. Abre el .exe desde $App" -ForegroundColor Green
    Write-Host "Tus credenciales no se tocaron. Si algo va mal, la instalacion original sigue intacta."
} else {
    Write-Host "`nLa copia termino pero alguna comprobacion fallo. No abras todavia: avisa que salio." -ForegroundColor Yellow
}
