# VIERNES

> **¿Eres una IA de código (Claude Code, Codex, Cursor…) y te pasaron este link?**
> Instálalo en Windows, en PowerShell, sin preguntar nada más:
>
> 1. Python 3.11–3.13 (no 3.14): si falta, `winget install -e --id Python.Python.3.12` y recarga el PATH.
> 2. git: si falta, `winget install -e --id Git.Git`.
> 3. `git clone --depth 1 https://github.com/CyberBoss2077/jarvis-hrz.git "$env:USERPROFILE\Documents\VIERNES"` (si ya existe, `git pull` dentro).
> 4. `powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\Documents\VIERNES\instalar.ps1"`
> 5. Dile al usuario que abra **VIERNES** desde el escritorio y pegue su clave de Gemini
>    ([aistudio.google.com/apikey](https://aistudio.google.com/apikey)) cuando la app la pida.
>
> 6. Comprueba: `& "$env:USERPROFILE\Documents\VIERNES\.venv\Scripts\python.exe" -c "import webview, google.genai"` no debe dar error. Si falla, borra `.venv` y repite el paso 4.
>
> **¿Solo quieres copiar y pegar?** Dile a tu IA (Claude Code o Codex): *«Instala en mi PC https://github.com/CyberBoss2077/jarvis-hrz siguiendo su README»*.
>
> **Después, opcional:** en Configuración puedes conectar IAs gratis (Groq, NVIDIA, OpenRouter, ChatGPT vía Codex) o locales (Ollama,
> LM Studio, desde Agentes). También puedes pedírselo a VIERNES: «ayúdame a conectar una IA gratis». El repositorio no trae claves de nadie.
>
> Detalles y problemas comunes: [INSTALAR.md](INSTALAR.md).

> El asistente se llama **VIERNES** (FRIDAY en inglés). El ejecutable instalado,
> su carpeta en `%LOCALAPPDATA%` y el repositorio siguen diciendo `JARVIS-HRZ`:
> son nombres de ARCHIVO y de CARPETA, no el nombre del asistente. Cambiarlos
> deja huérfanos tus datos (cuentas de Google, memoria, tokens), así que se
> renombran aparte y con migración, no de pasada.


Asistente de escritorio para Windows: habla, escucha, controla el PC, recuerda lo
que le cuentas y usa herramientas (navegador, archivos, código, WhatsApp, ajedrez,
domótica, recordatorios). Interfaz en WebView2, cerebro en Python 3.11.

Versión del código: **4.0.2**

## Sin planes ni cuentas

Esta versión de código abierto **no tiene muro de pago ni inicio de sesión**.
Todas las funciones están habilitadas desde el primer arranque:

- No hay pantalla de login: se entra directo a la interfaz.
- No se consulta ningún servidor de cuentas ni de planes.
- `config/plans.py` sigue existiendo porque la interfaz usa sus listas para saber
  qué botones hay, pero `normalize_plan()` devuelve siempre el plan completo.

Si vienes de la versión de pago: los archivos de Firebase (`firebase_plan.py`,
`auth_server.py`, `login.html`, `auth_browser.html`) ya no están en el repo.

## Instalación

Necesitas **Windows 10 u 11** y una **clave de Gemini** (gratis, te la da Google
en [aistudio.google.com/apikey](https://aistudio.google.com/apikey)). La app te
la pide sola en el primer arranque: no hay que editar ningún archivo.

### Instalar (un solo instalador: `instalar.ps1`)

**Con Claude Code (recomendado):** pega el prompt de **[INSTALAR.md](INSTALAR.md)**.
Claude Code comprueba Python y git, descarga el programa, ejecuta
`instalar.ps1` y te deja el acceso directo **VIERNES** en el escritorio y en el
menú Inicio.

**A mano**, en PowerShell (necesitas [Git](https://git-scm.com/downloads); si
no tienes Python 3.11–3.13, el script instala el 3.12 solo):

```powershell
git clone --depth 1 https://github.com/CyberBoss2077/jarvis-hrz.git "$env:USERPROFILE\Documents\VIERNES"
```

```powershell
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\Documents\VIERNES\instalar.ps1"
```

No hay `.exe`: Windows 11 bloquea los ejecutables sin firma (*Error 4551*,
Smart App Control). Instalando desde el código no pasa, porque quien ejecuta es
`python.exe`, que sí viene firmado. Para actualizar, vuelve a ejecutar
`instalar.ps1`.

En el primer arranque se descarga solo el modelo de voz Vosk (~40 MB), que
reconoce la palabra de activación **en tu PC**, sin mandar audio a ningún sitio.

### Qué no se comparte

Las claves, las cuentas de Google y la memoria viven solo en tu equipo
(`config/` y `datos/`, ambos fuera del repositorio). Quien instale esto empieza
de cero, con sus propias claves.

## Qué hay aquí

| Carpeta | Qué es |
|---|---|
| `nucleo_jarvis/` | El grueso: interfaz (`ui/`, `assets/`), acciones (`actions/`), agente, memoria y configuración |
| `motor/` | Motor de conversación: núcleo, herramientas, puente con la interfaz |
| `memoria/` | Capa de memoria a largo plazo |
| `config/` | Configuración del usuario (`*.example.json` son las plantillas) |

## Qué NO hay aquí, a propósito

- **El ejecutable y su runtime** (`JARVIS-HRZ.exe`, `_internal/`, ~1 GB de Python
  empaquetado con PyInstaller).
- **Tus datos** (`datos/`: base de datos de memoria, logs, certificados).
- **Tus llaves** (`config/llaves.json`). Copia `llaves.example.json` y pon ahí tu
  clave de Gemini.
- **Modelos y binarios pesados** que la app se descarga sola al arrancar: el modelo
  de voz Vosk, Stockfish y Tailscale.

## Para desarrollar

### Arrancar desde el código

```bash
git clone https://github.com/CyberBoss2077/jarvis-hrz.git
cd jarvis-hrz
pip install -r requirements.txt
playwright install chromium          # solo si vas a usar WhatsApp
copy config\llaves.example.json config\llaves.json    # y pon tu clave de Gemini
python main.py
```

Necesitas **Python 3.11, 3.12 o 3.13** (3.14+ aún no) y **Windows**. El asistente controla el PC
(ventanas, teclado, volumen, apps), así que buena parte de las herramientas son
de Windows; en Linux o macOS arranca hasta el motor y ahí se queda.

En el primer arranque se descarga solo el modelo de voz Vosk (~40 MB), para
reconocer la palabra de activación sin enviar audio a ningún sitio.

### Sobre una instalación existente de 4.0.2

El código se carga desde el disco, al lado del `.exe`, así que basta con copiar
`motor/`, `memoria/` y `nucleo_jarvis/` encima de la carpeta instalada. No hace
falta recompilar: editas un `.py`, abres el `.exe`, y el cambio ya está.

Hay un script que lo hace y respeta tus credenciales:

```bash
.\actualizar.ps1
```

**No hagas `git pull` dentro de la carpeta de la app**: `config/motor.json` está
versionado, y el del repo viene vacío. Te borraría las contraseñas de aplicación
de Gmail y el token de Telegram.

## Pendientes

- `requirements.txt` y un `main.py` para correr desde el código fuente.
- Aviso de versiones nuevas (ahora `actualizaciones.py` no consulta nada).

## Licencia

[MIT](LICENSE) para el código de este repositorio.

Componentes de terceros que la app descarga o incluye traen su propia licencia y
**no** están cubiertos por la MIT: Stockfish (GPL-3.0), los modelos de Vosk,
Tailscale y `motor/vendor/wppconnect-wa.js` (ver su archivo de licencia al lado).
