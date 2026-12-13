; instalador.iss — Instalador de VIERNES (Inno Setup).
;
; POR QUE UN INSTALADOR Y NO UN .EXE SUELTO
; El programa son ~500 MB: el ejecutable mas el runtime de Python (_internal)
; mas el codigo de la app. Caben tres formas de repartirlo:
;
;   · Un .zip. Funciona, pero hay que descomprimirlo ENTERO y la gente abre el
;     .exe desde dentro del zip, o se baja por error el codigo fuente que
;     GitHub cuelga de cada release. Es lo que pasaba.
;   · Un unico .exe con PyInstaller --onefile. Es un solo archivo, si, pero
;     descomprime esos 500 MB en una carpeta temporal CADA VEZ que se abre:
;     arranque lentisimo y medio giga escrito en cada uso.
;   · Un instalador. Un solo archivo que se descarga y se ejecuta, deja todo
;     en su sitio UNA vez, crea los accesos directos con el icono y se puede
;     desinstalar desde Windows. Es lo que usaba la version original.
;
; Se compila en la maquina Windows de GitHub Actions (ver construir-exe.yml).

#define Nombre "VIERNES"
#define Version "4.1.0"
#define Ejecutable "VIERNES.exe"

[Setup]
; Identidad del programa para Windows. NO cambiar entre versiones:
; es lo que hace que una instalacion nueva ACTUALICE la anterior
; en vez de dejar dos VIERNES en Agregar o quitar programas.
AppId={{0168F9EB-B273-4036-AC87-DCBF71012830}
AppName={#Nombre}
AppVersion={#Version}
AppVerName={#Nombre} {#Version}
AppPublisher=CyberBoss2077
AppSupportURL=https://github.com/CyberBoss2077/jarvis-hrz
DefaultDirName={autopf}\{#Nombre}
DefaultGroupName={#Nombre}
OutputDir=salida
OutputBaseFilename={#Nombre}-Instalador
SetupIconFile=nucleo_jarvis\assets\img\logo-IA.ico
UninstallDisplayIcon={app}\{#Ejecutable}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
; Sin permisos de administrador: se instala en la carpeta del usuario. Pedir
; admin hace que mucha gente cancele, y el programa no lo necesita para nada.
PrivilegesRequired=lowest
DisableProgramGroupPage=yes

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "escritorio"; Description: "Crear un acceso directo en el escritorio"; GroupDescription: "Accesos directos:"

[Files]
Source: "dist\{#Nombre}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#Nombre}"; Filename: "{app}\{#Ejecutable}"
Name: "{autodesktop}\{#Nombre}"; Filename: "{app}\{#Ejecutable}"; Tasks: escritorio

[Run]
Filename: "{app}\{#Ejecutable}"; Description: "Abrir {#Nombre} ahora"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; La configuracion y la memoria del usuario viven aqui. Se borran solo al
; desinstalar, nunca al actualizar.
Type: filesandordirs; Name: "{app}\datos"
Type: filesandordirs; Name: "{app}\config"
