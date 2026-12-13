# =============================================================================
#  JARVIS-HRZ  //  system_ops.ps1
#  Operaciones de sistema que PowerShell no resuelve con un solo comando.
#
#  Existe porque cosas como "enciende el Bluetooth" o "empareja los auriculares"
#  no son un cmdlet: hay que pasar por las APIs WinRT de Windows, con su patrón
#  asíncrono, y eso desde PowerShell 5 es incómodo de escribir en una línea. Aquí
#  quedan encapsuladas como funciones con nombre, para que VIERNES pueda pedirlas
#  directamente sin generar código frágil cada vez.
#
#  Uso:  system_ops.ps1 -Accion <nombre> [-Objetivo <texto>] [-Valor <texto>]
# =============================================================================
param(
    [Parameter(Mandatory = $true)][string]$Accion,
    [string]$Objetivo = "",
    [string]$Valor = ""
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

# ── Soporte para llamar APIs WinRT asíncronas desde PowerShell 5 ─────────────
# WinRT devuelve IAsyncOperation; PowerShell 5 no sabe esperarlo por sí solo, así
# que se toma el AsTask correcto por reflexión y se espera el Task resultante.
Add-Type -AssemblyName System.Runtime.WindowsRuntime -ErrorAction SilentlyContinue
$script:AsTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Esperar($operacion, $tipo, $ms = 12000) {
    $metodo = $script:AsTask.MakeGenericMethod($tipo)
    $tarea = $metodo.Invoke($null, @($operacion))
    if (-not $tarea.Wait($ms)) { throw "La operación del sistema no respondió en $($ms/1000)s." }
    $tarea.Result
}

function Titulo($texto) {
    Write-Host ""
    Write-Host "  $texto" -ForegroundColor Cyan
    Write-Host "  $('─' * [Math]::Min(70, $texto.Length + 4))" -ForegroundColor DarkCyan
}

# ── Radios: Bluetooth y WiFi ──────────────────────────────────────────────────
function Obtener-Radios {
    $null = [Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType = WindowsRuntime]
    $null = [Windows.Devices.Radios.RadioAccessStatus, Windows.System.Devices, ContentType = WindowsRuntime]
    $acceso = Esperar ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
    if ("$acceso" -ne 'Allowed') {
        throw "Windows no concede acceso a las radios (estado: $acceso). Revisá Privacidad > Radios."
    }
    Esperar ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
}

function Cambiar-Radio($tipo, $encender) {
    $null = [Windows.Devices.Radios.RadioState, Windows.System.Devices, ContentType = WindowsRuntime]
    $destino = if ($encender) { 'On' } else { 'Off' }
    $radios = @(Obtener-Radios | Where-Object { "$($_.Kind)" -eq $tipo })
    if ($radios.Count -eq 0) { throw "Este equipo no tiene radio $tipo." }

    foreach ($r in $radios) {
        if ("$($r.State)" -eq $destino) {
            Write-Host "  $tipo ya estaba $(if($encender){'encendido'}else{'apagado'})." -ForegroundColor DarkGray
            continue
        }
        $res = Esperar ($r.SetStateAsync([Windows.Devices.Radios.RadioState]$destino)) ([Windows.Devices.Radios.RadioAccessStatus])
        if ("$res" -ne 'Allowed') { throw "Windows rechazó el cambio de $tipo (estado: $res)." }
        Write-Host "  $tipo $(if($encender){'ENCENDIDO'}else{'APAGADO'})." -ForegroundColor Green
    }
}

function Estado-Radios {
    Titulo "Radios del equipo"
    foreach ($r in Obtener-Radios) {
        $color = if ("$($r.State)" -eq 'On') { 'Green' } else { 'DarkGray' }
        Write-Host ("  {0,-22} {1,-12} {2}" -f $r.Name, $r.Kind, $r.State) -ForegroundColor $color
    }
}

# ── Bluetooth: descubrir y emparejar ─────────────────────────────────────────
function Selectores-Bluetooth {
    # Se usan los selectores OFICIALES de la API en vez de escribir la cadena AEP
    # a mano: la construida a mano se queda colgada hasta el timeout, mientras que
    # GetDeviceSelector() devuelve la consulta correcta al instante.
    $sel = @()
    try {
        $null = [Windows.Devices.Bluetooth.BluetoothDevice, Windows.Devices.Bluetooth, ContentType = WindowsRuntime]
        $sel += [Windows.Devices.Bluetooth.BluetoothDevice]::GetDeviceSelector()
    } catch {}
    try {
        $null = [Windows.Devices.Bluetooth.BluetoothLEDevice, Windows.Devices.Bluetooth, ContentType = WindowsRuntime]
        $sel += [Windows.Devices.Bluetooth.BluetoothLEDevice]::GetDeviceSelector()
    } catch {}
    if ($sel.Count -eq 0) { throw "Este Windows no expone la API de Bluetooth." }
    $sel
}

function Buscar-Dispositivos-BT($ms = 15000) {
    $null = [Windows.Devices.Enumeration.DeviceInformation, Windows.Devices.Enumeration, ContentType = WindowsRuntime]
    $tipo = [Windows.Devices.Enumeration.DeviceInformationCollection]
    $vistos = [ordered]@{}
    foreach ($sel in (Selectores-Bluetooth)) {
        try {
            $encontrados = Esperar ([Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($sel)) $tipo $ms
            foreach ($d in $encontrados) {
                if ([string]::IsNullOrWhiteSpace($d.Name)) { continue }
                if (-not $vistos.Contains($d.Id)) { $vistos[$d.Id] = $d }
            }
        } catch {
            Write-Host "  (un selector no respondió: $($_.Exception.Message))" -ForegroundColor DarkYellow
        }
    }
    $vistos
}

function Escanear-Bluetooth($segundos = 12) {
    Titulo "Dispositivos Bluetooth detectados"
    $vistos = Buscar-Dispositivos-BT ($segundos * 1000)

    if ($vistos.Count -eq 0) {
        Write-Host "  No apareció ningún dispositivo. Comprobá que el Bluetooth esté encendido" -ForegroundColor Yellow
        Write-Host "  y que el aparato esté en modo emparejamiento." -ForegroundColor Yellow
        return
    }

    # El estado de emparejamiento se cruza con PnP: los endpoints AEP informan
    # IsPaired=False incluso para aparatos que Windows tiene vinculados, así que
    # fiarse solo de la API daría una lista engañosa.
    $pnp = @(Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue |
             Where-Object { $_.Present -and $_.FriendlyName })

    Write-Host ("  {0,-38} {1}" -f 'DISPOSITIVO', 'ESTADO') -ForegroundColor DarkGray
    foreach ($d in ($vistos.Values | Sort-Object Name)) {
        $vinculado = [bool]($pnp | Where-Object { $_.FriendlyName -like "*$($d.Name)*" })
        $estado = if ($vinculado) { 'vinculado' } elseif ($d.Pairing.CanPair) { 'listo para vincular' } else { 'detectado' }
        $color = if ($vinculado) { 'Green' } else { 'White' }
        Write-Host ("  {0,-38} {1}" -f $d.Name, $estado) -ForegroundColor $color
    }
    Write-Host ""
    Write-Host "  $($vistos.Count) dispositivos. Para vincular uno, pedímelo por su nombre." -ForegroundColor DarkGray
}

function Emparejar-Bluetooth($nombre) {
    if ([string]::IsNullOrWhiteSpace($nombre)) { throw "Hace falta el nombre del dispositivo a emparejar." }
    Titulo "Emparejando con '$nombre'"
    $null = [Windows.Devices.Enumeration.DevicePairingProtectionLevel, Windows.Devices.Enumeration, ContentType = WindowsRuntime]

    $vistos = Buscar-Dispositivos-BT 15000
    $objetivo = $vistos.Values | Where-Object { $_.Name -like "*$nombre*" } | Select-Object -First 1
    if (-not $objetivo) {
        $cerca = ($vistos.Values | ForEach-Object { $_.Name }) -join ', '
        throw "No encontré ningún dispositivo Bluetooth que se llame como '$nombre'.$(if($cerca){" Detecté: $cerca."})"
    }

    Write-Host "  Encontrado: $($objetivo.Name)" -ForegroundColor White
    if ($objetivo.Pairing.IsPaired) {
        Write-Host "  Ya estaba emparejado." -ForegroundColor Green
        return
    }
    if (-not $objetivo.Pairing.CanPair) { throw "'$($objetivo.Name)' no admite emparejarse desde aquí." }

    # PairAsync sin custom pairing acepta los emparejamientos que no piden PIN.
    # Los que exigen confirmar un código necesitan la ventana de Windows, así que
    # en ese caso se avisa en vez de fallar en silencio.
    $res = Esperar ($objetivo.Pairing.PairAsync([Windows.Devices.Enumeration.DevicePairingProtectionLevel]::None)) `
        ([Windows.Devices.Enumeration.DevicePairingResult]) 45000
    $estado = "$($res.Status)"
    if ($estado -eq 'Paired' -or $estado -eq 'AlreadyPaired') {
        Write-Host "  Emparejado correctamente." -ForegroundColor Green
    } elseif ($estado -eq 'ConfirmationNeeded' -or $estado -eq 'AuthenticationTimeout') {
        Write-Host "  Este aparato pide confirmar un código." -ForegroundColor Yellow
        Write-Host "  Abro la pantalla de Bluetooth de Windows para que lo confirmes." -ForegroundColor Yellow
        Start-Process "ms-settings:bluetooth"
    } else {
        throw "El emparejamiento no se completó (estado: $estado)."
    }
}

function Desemparejar-Bluetooth($nombre) {
    if ([string]::IsNullOrWhiteSpace($nombre)) { throw "Hace falta el nombre del dispositivo." }
    Titulo "Desvinculando '$nombre'"
    $vistos = Buscar-Dispositivos-BT 15000
    $d = $vistos.Values |
        Where-Object { $_.Name -like "*$nombre*" -and $_.Pairing.IsPaired } |
        Select-Object -First 1
    if (-not $d) { throw "No encontré ningún dispositivo emparejado que se llame como '$nombre'." }
    $res = Esperar ($d.Pairing.UnpairAsync()) ([Windows.Devices.Enumeration.DeviceUnpairingResult]) 20000
    Write-Host "  $($d.Name): $($res.Status)" -ForegroundColor Green
}

# ── Red: mapa de la LAN ──────────────────────────────────────────────────────
function Escanear-Red {
    Titulo "Rastreando la red local"

    # Se elige la interfaz que TIENE LA PUERTA DE ENLACE, no la primera que
    # aparezca. En equipos con WSL, Hyper-V, VirtualBox o VPN hay varias IPv4
    # activas, y las virtuales suelen ir antes en la lista: sin este filtro se
    # escaneaba la red interna del hipervisor (172.x) en vez de la red de casa.
    $ruta = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
        Sort-Object RouteMetric, ifMetric | Select-Object -First 1
    $puerta = $ruta.NextHop

    $candidatas = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' })

    $ipInfo = $null
    if ($ruta) {
        $ipInfo = $candidatas | Where-Object { $_.InterfaceIndex -eq $ruta.InterfaceIndex } | Select-Object -First 1
    }
    if (-not $ipInfo -and $puerta) {
        # Respaldo: la IP que comparte los tres primeros octetos con la puerta.
        $basePuerta = ($puerta -split '\.')[0..2] -join '.'
        $ipInfo = $candidatas | Where-Object { $_.IPAddress -like "$basePuerta.*" } | Select-Object -First 1
    }
    if (-not $ipInfo) {
        $ipInfo = $candidatas | Sort-Object -Property SkipAsSource, InterfaceMetric | Select-Object -First 1
    }
    if (-not $ipInfo) { throw "No encontré una dirección IPv4 activa. ¿Hay conexión de red?" }

    $mi = $ipInfo.IPAddress
    $prefijo = $ipInfo.PrefixLength
    $base = ($mi -split '\.')[0..2] -join '.'
    $nombreIf = (Get-NetAdapter -InterfaceIndex $ipInfo.InterfaceIndex -ErrorAction SilentlyContinue).Name
    Write-Host "  Mi dirección : $mi/$prefijo$(if($nombreIf){"   ($nombreIf)"})" -ForegroundColor White
    Write-Host "  Rango        : $base.1 - $base.254" -ForegroundColor DarkGray
    if ($puerta) { Write-Host "  Puerta enlace: $puerta" -ForegroundColor DarkGray }
    Write-Host ""
    Write-Host "  Barriendo 254 direcciones en paralelo..." -ForegroundColor DarkGray

    # Ping en paralelo con SendPingAsync: un barrido secuencial de 254 hosts
    # tardaría minutos; así son unos pocos segundos.
    $tareas = @{}
    foreach ($i in 1..254) {
        $ip = "$base.$i"
        $tareas[$ip] = (New-Object System.Net.NetworkInformation.Ping).SendPingAsync($ip, 900)
    }
    try { [Threading.Tasks.Task]::WaitAll(@($tareas.Values), 6000) | Out-Null } catch {}

    $vivos = @()
    foreach ($ip in $tareas.Keys) {
        try {
            $t = $tareas[$ip]
            if ($t.IsCompleted -and $t.Result.Status -eq 'Success') {
                $vivos += [pscustomobject]@{ IP = $ip; MS = $t.Result.RoundtripTime }
            }
        } catch {}
    }

    # La tabla ARP delata equipos que no responden al ping pero sí están.
    $arp = @{}
    foreach ($v in (Get-NetNeighbor -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                    Where-Object { $_.State -in 'Reachable', 'Stale', 'Permanent' })) {
        $arp[$v.IPAddress] = $v.LinkLayerAddress
    }
    foreach ($ip in $arp.Keys) {
        if ($ip -notlike "$base.*") { continue }
        if ($vivos | Where-Object { $_.IP -eq $ip }) { continue }
        # El broadcast y la multidifusión no son dispositivos: aparecen en la
        # tabla ARP pero listarlos solo confunde al usuario.
        if ($arp[$ip] -eq 'FF-FF-FF-FF-FF-FF' -or $ip.EndsWith('.255')) { continue }
        if ($arp[$ip] -like '01-00-5E-*') { continue }
        $vivos += [pscustomobject]@{ IP = $ip; MS = -1 }
    }

    if ($vivos.Count -eq 0) {
        Write-Host "  No respondió nadie. Puede que el firewall bloquee el ping." -ForegroundColor Yellow
        return
    }

    Write-Host ""
    Write-Host ("  {0,-16} {1,-8} {2,-19} {3}" -f 'IP', 'LATENCIA', 'MAC', 'NOMBRE') -ForegroundColor DarkGray
    foreach ($h in ($vivos | Sort-Object { [int](($_.IP -split '\.')[3]) })) {
        $mac = if ($arp.ContainsKey($h.IP)) { $arp[$h.IP] } else { '—' }
        # La resolución inversa falla en la mayoría de IPs domésticas. Se silencia
        # del todo: sin esto, cada host sin nombre escribía una excepción en la
        # salida y el informe quedaba ilegible.
        $nombre = ''
        try {
            $nombre = [System.Net.Dns]::GetHostEntry($h.IP).HostName
        } catch {
            $nombre = ''
        }
        $Error.Clear()
        $etiqueta = if ($h.IP -eq $mi) { 'este equipo' }
                    elseif ($h.IP -eq $puerta) { 'router' }
                    elseif ($nombre) { $nombre } else { '' }
        $lat = if ($h.MS -ge 0) { "$($h.MS) ms" } else { 'ARP' }
        $color = if ($h.IP -eq $mi) { 'Cyan' } elseif ($h.IP -eq $puerta) { 'Yellow' } else { 'White' }
        Write-Host ("  {0,-16} {1,-8} {2,-19} {3}" -f $h.IP, $lat, $mac, $etiqueta) -ForegroundColor $color
    }
    Write-Host ""
    Write-Host "  $($vivos.Count) dispositivos detectados." -ForegroundColor Green
}

function Escanear-Puertos($host_, $puertos) {
    if ([string]::IsNullOrWhiteSpace($host_)) { throw "Hace falta la IP o el nombre del equipo." }
    Titulo "Puertos abiertos en $host_"
    $lista = if ($puertos) {
        $puertos -split '[,\s]+' | Where-Object { $_ } | ForEach-Object { [int]$_ }
    } else {
        @(21, 22, 23, 25, 53, 80, 110, 135, 139, 143, 443, 445, 993, 995,
          1433, 3306, 3389, 5432, 5900, 8080, 8443)
    }
    $conocidos = @{
        21='FTP'; 22='SSH'; 23='Telnet'; 25='SMTP'; 53='DNS'; 80='HTTP'; 110='POP3';
        135='RPC'; 139='NetBIOS'; 143='IMAP'; 443='HTTPS'; 445='SMB'; 993='IMAPS';
        995='POP3S'; 1433='SQL Server'; 3306='MySQL'; 3389='Escritorio remoto';
        5432='PostgreSQL'; 5900='VNC'; 8080='HTTP alt'; 8443='HTTPS alt'
    }
    $abiertos = 0
    foreach ($p in $lista) {
        $c = New-Object System.Net.Sockets.TcpClient
        try {
            if ($c.ConnectAsync($host_, $p).Wait(700)) {
                $svc = if ($conocidos.ContainsKey($p)) { $conocidos[$p] } else { '' }
                Write-Host ("  {0,-7} ABIERTO   {1}" -f $p, $svc) -ForegroundColor Green
                $abiertos++
            }
        } catch {} finally { $c.Close() }
    }
    if ($abiertos -eq 0) { Write-Host "  No hay puertos abiertos entre los revisados." -ForegroundColor DarkGray }
    else { Write-Host "`n  $abiertos puertos abiertos." -ForegroundColor Green }
}

function Estado-Red {
    Titulo "Estado de la red"
    Get-NetAdapter -ErrorAction SilentlyContinue |
        Where-Object { $_.Status -eq 'Up' } |
        Format-Table -AutoSize Name, InterfaceDescription, LinkSpeed, MacAddress | Out-String -Stream |
        ForEach-Object { if ($_.Trim()) { Write-Host "  $_" } }
    $wifi = netsh wlan show interfaces 2>$null | Select-String 'SSID|Señal|Signal' |
        ForEach-Object { $_.ToString().Trim() }
    if ($wifi) {
        Write-Host ""
        Write-Host "  WiFi:" -ForegroundColor Cyan
        $wifi | ForEach-Object { Write-Host "    $_" }
    }
}

# ── Energía ──────────────────────────────────────────────────────────────────
# Se usa shutdown.exe: es el camino que respeta las políticas de Windows y avisa
# a las aplicaciones para que guarden.
#
# Todo lo que interrumpe la sesión (apagar, reiniciar, cerrar sesión) pasa antes
# por una cuenta regresiva cancelable con ESC. Un malentendido al dictar no debe
# costarle al usuario el trabajo que tenía abierto: hasta que el contador llega
# a cero, nada es definitivo.

# Barra de progreso hecha con bloques, para que se vea cuánto queda de un vistazo.
function Barra($restante, $total, $ancho = 44) {
    $hechos = [int](($total - $restante) / [double]$total * $ancho)
    if ($hechos -lt 0) { $hechos = 0 }
    if ($hechos -gt $ancho) { $hechos = $ancho }
    "$('█' * $hechos)$('░' * ($ancho - $hechos))"
}

# Cuenta regresiva en pantalla. Devuelve $true si se debe seguir, $false si el
# usuario canceló con ESC.
function CuentaRegresiva($titulo, $advertencia, $segundos) {
    $ancho = 62
    Write-Host ""
    Write-Host "  ╔$('═' * $ancho)╗" -ForegroundColor Red
    Write-Host ("  ║{0,-$ancho}║" -f "") -ForegroundColor Red
    Write-Host ("  ║{0}║" -f ("  $titulo".PadRight($ancho))) -ForegroundColor Red
    Write-Host ("  ║{0}║" -f ("  $advertencia".PadRight($ancho))) -ForegroundColor DarkGray
    Write-Host ("  ║{0,-$ancho}║" -f "") -ForegroundColor Red
    Write-Host "  ╚$('═' * $ancho)╝" -ForegroundColor Red
    Write-Host ""
    # Dos líneas en vez de una: el aviso completo pasaba de los 66 caracteres del
    # marco y quedaba desalineado respecto al recuadro rojo.
    Write-Host "   [ESCAPE]  cancelar y no hacer nada" -ForegroundColor Yellow
    Write-Host "   [ENTER]   confirmar ahora, sin esperar" -ForegroundColor DarkGray
    Write-Host ""

    # Vaciar el buffer: una tecla pulsada antes no debe contar como respuesta.
    try { while ([Console]::KeyAvailable) { [void][Console]::ReadKey($true) } } catch {}

    $total = $segundos
    $restante = $segundos
    $fin = (Get-Date).AddSeconds($segundos)

    while ($restante -gt 0) {
        $color = if ($restante -le 5) { 'Red' } elseif ($restante -le 10) { 'Yellow' } else { 'Cyan' }
        $texto = "   [ {0,3}s ]  {1}" -f $restante, (Barra $restante $total)
        Write-Host "`r$texto" -NoNewline -ForegroundColor $color

        # Sondeo cada 100 ms: la tecla responde al instante y el contador no se
        # desfasa porque el tiempo restante se recalcula contra la hora de fin.
        for ($i = 0; $i -lt 10; $i++) {
            if ([Console]::KeyAvailable) {
                $tecla = [Console]::ReadKey($true)
                if ($tecla.Key -eq 'Escape') {
                    Write-Host ""
                    Write-Host ""
                    Write-Host "   ✖ CANCELADO. No se toca nada." -ForegroundColor Green
                    Write-Host ""
                    return $false
                }
                if ($tecla.Key -eq 'Enter') {
                    Write-Host ""
                    Write-Host ""
                    Write-Host "   ▶ Confirmado. Ejecutando ahora." -ForegroundColor Yellow
                    return $true
                }
            }
            Start-Sleep -Milliseconds 100
        }
        $restante = [int][Math]::Ceiling(((Get-Date) - $fin).TotalSeconds * -1)
        if ($restante -lt 0) { $restante = 0 }
    }

    Write-Host "`r   [   0s ]  $('█' * 44)" -ForegroundColor Red
    Write-Host ""
    return $true
}

function Energia($accion, $segundos) {
    $s = if ($segundos) { [int]$segundos } else { 15 }
    # Suelo de 10 s: por debajo, la ventana para reaccionar y leer el aviso es
    # demasiado corta para que la cancelación sirva de algo.
    if ($s -lt 10) { $s = 10 }

    switch ($accion) {
        'reiniciar' {
            if (-not (CuentaRegresiva "REINICIO DEL SISTEMA" "Se cerrarán todos los programas abiertos." $s)) { return }
            shutdown.exe /r /t 0 /c "VIERNES: reinicio confirmado por el usuario."
        }
        'apagar' {
            if (-not (CuentaRegresiva "APAGADO DEL SISTEMA" "Se cerrarán todos los programas abiertos." $s)) { return }
            shutdown.exe /s /t 0 /c "VIERNES: apagado confirmado por el usuario."
        }
        'cancelar' {
            Titulo "Cancelando apagado o reinicio"
            # Si no había nada programado, shutdown /a devuelve error 1116. No es
            # un fallo: simplemente no hay nada que anular.
            # 'SilentlyContinue' local: shutdown.exe escribe en stderr cuando no
            # hay nada programado (error 1116) y PowerShell lo convierte en un
            # registro de $Error. El supervisor mira $Error para detectar fallos
            # no terminantes, así que sin esto el trabajo salía en rojo y VIERNES
            # informaba de un error donde no lo hay.
            $antes = $ErrorActionPreference
            $ErrorActionPreference = 'SilentlyContinue'
            $null = (shutdown.exe /a 2>&1) | Out-String
            $codigo = $LASTEXITCODE
            $Error.Clear()
            $ErrorActionPreference = $antes

            if ($codigo -eq 0) {
                Write-Host "  Cancelado." -ForegroundColor Green
            } else {
                Write-Host "  No había ningún apagado ni reinicio pendiente." -ForegroundColor Yellow
            }
            # "No había nada que cancelar" es una respuesta válida, no un fallo:
            # se repone el código de salida a 0.
            cmd /c exit 0
        }
        'cerrar_sesion' {
            # Cerrar sesión es tan destructivo como apagar: cierra todo sin
            # guardar. Antes salía directo con shutdown /l, sin retardo ni forma
            # de frenarlo.
            if (-not (CuentaRegresiva "CIERRE DE SESIÓN DE WINDOWS" "Se cerrarán todos los programas sin guardar." $s)) { return }
            shutdown.exe /l
        }
        'suspender' {
            Titulo "Suspendiendo el equipo"
            Add-Type -AssemblyName System.Windows.Forms
            [System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)
        }
        'hibernar' { Titulo "Hibernando"; shutdown.exe /h }
        'bloquear' { Titulo "Bloqueando"; rundll32.exe user32.dll, LockWorkStation }
        default { throw "Acción de energía no reconocida: $accion" }
    }
}

# ── Dispositivos conectados ──────────────────────────────────────────────────
function Listar-Dispositivos($filtro) {
    Titulo "Dispositivos del equipo$(if($filtro){" (filtro: $filtro)"})"
    $d = Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.Present }
    if ($filtro) { $d = $d | Where-Object { $_.FriendlyName -like "*$filtro*" -or $_.Class -like "*$filtro*" } }
    $d | Sort-Object Class, FriendlyName |
        Select-Object -First 60 Status, Class, FriendlyName |
        Format-Table -AutoSize | Out-String -Stream |
        ForEach-Object { if ($_.Trim()) { Write-Host "  $_" } }
}

function Info-Sistema {
    Titulo "Resumen del equipo"
    $os = Get-CimInstance Win32_OperatingSystem
    $cs = Get-CimInstance Win32_ComputerSystem
    $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
    $ramGB = [Math]::Round($cs.TotalPhysicalMemory / 1GB, 1)
    $libreGB = [Math]::Round($os.FreePhysicalMemory / 1MB, 1)
    $arranque = $os.LastBootUpTime
    $activo = (Get-Date) - $arranque

    $filas = [ordered]@{
        'Equipo'       = "$($cs.Name)  ($($cs.Manufacturer) $($cs.Model))"
        'Sistema'      = "$($os.Caption)  build $($os.BuildNumber)"
        'Procesador'   = "$($cpu.Name.Trim())  ($($cpu.NumberOfCores) núcleos)"
        'Memoria'      = "$ramGB GB totales,  $libreGB GB libres"
        'Encendido'    = "hace $([int]$activo.TotalHours) h $($activo.Minutes) min"
        'Usuario'      = "$env:USERDOMAIN\$env:USERNAME"
    }
    # Una sola llamada por fila: con -NoNewline la etiqueta y su valor viajan en
    # registros distintos y en la captura de VIERNES aparecían en líneas separadas.
    foreach ($k in $filas.Keys) {
        Write-Host ("  {0,-13} {1}" -f $k, $filas[$k]) -ForegroundColor White
    }

    Write-Host ""
    Write-Host "  Discos:" -ForegroundColor Cyan
    Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" | ForEach-Object {
        $totGB = [Math]::Round($_.Size / 1GB, 1)
        $libGB = [Math]::Round($_.FreeSpace / 1GB, 1)
        $pct = if ($_.Size) { [int](100 - ($_.FreeSpace / $_.Size * 100)) } else { 0 }
        $barra = ('█' * [int]($pct / 5)).PadRight(20, '░')
        $color = if ($pct -ge 90) { 'Red' } elseif ($pct -ge 75) { 'Yellow' } else { 'Green' }
        Write-Host ("    {0}  {1}  {2}% usado   {3} GB libres de {4} GB" -f `
            $_.DeviceID, $barra, $pct, $libGB, $totGB) -ForegroundColor $color
    }
}

# ── Despachador ──────────────────────────────────────────────────────────────
try {
    switch ($Accion.ToLower()) {
        'bluetooth_on'      { Cambiar-Radio 'Bluetooth' $true }
        'bluetooth_off'     { Cambiar-Radio 'Bluetooth' $false }
        'wifi_on'           { Cambiar-Radio 'WiFi' $true }
        'wifi_off'          { Cambiar-Radio 'WiFi' $false }
        'radios_estado'     { Estado-Radios }
        'bluetooth_scan'    { Escanear-Bluetooth $(if ($Valor) { [int]$Valor } else { 12 }) }
        'bluetooth_pair'    { Emparejar-Bluetooth $Objetivo }
        'bluetooth_unpair'  { Desemparejar-Bluetooth $Objetivo }
        'red_scan'          { Escanear-Red }
        'red_estado'        { Estado-Red }
        'puertos_scan'      { Escanear-Puertos $Objetivo $Valor }
        'dispositivos'      { Listar-Dispositivos $Objetivo }
        'info'              { Info-Sistema }
        'reiniciar'         { Energia 'reiniciar' $Valor }
        'apagar'            { Energia 'apagar' $Valor }
        'cancelar_apagado'  { Energia 'cancelar' $null }
        'cerrar_sesion'     { Energia 'cerrar_sesion' $Valor }
        'suspender'         { Energia 'suspender' $null }
        'hibernar'          { Energia 'hibernar' $null }
        'bloquear'          { Energia 'bloquear' $null }
        default {
            throw "Acción desconocida: '$Accion'. Disponibles: bluetooth_on, bluetooth_off, wifi_on, wifi_off, radios_estado, bluetooth_scan, bluetooth_pair, bluetooth_unpair, red_scan, red_estado, puertos_scan, dispositivos, info, reiniciar, apagar, cancelar_apagado, cerrar_sesion, suspender, hibernar, bloquear."
        }
    }
    Write-Host ""
    exit 0
} catch {
    Write-Host ""
    Write-Host "  ✗ $($_.Exception.Message)" -ForegroundColor Red
    Write-Host ""
    exit 1
}
