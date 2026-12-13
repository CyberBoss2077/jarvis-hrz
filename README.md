# VIERNES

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

## Cómo usarlo

La forma práctica hoy: **sobre una instalación de 4.0.2**. El código de la app se
carga desde el disco, al lado del `.exe`, así que basta con copiar `motor/`,
`memoria/` y `nucleo_jarvis/` encima de la carpeta instalada
(`%LOCALAPPDATA%\Programs\JARVIS-HRZ`). No hace falta recompilar: editas un `.py`,
abres el `.exe`, y el cambio ya está.

Arrancar **solo desde este repo** todavía no se puede: el script de entrada va
dentro del `.exe` y aquí no hay `requirements.txt`. Está en la lista de pendientes.

## Pendientes

- `requirements.txt` y un `main.py` para correr desde el código fuente.
- Aviso de versiones nuevas (ahora `actualizaciones.py` no consulta nada).

## Licencia

[MIT](LICENSE) para el código de este repositorio.

Componentes de terceros que la app descarga o incluye traen su propia licencia y
**no** están cubiertos por la MIT: Stockfish (GPL-3.0), los modelos de Vosk,
Tailscale y `motor/vendor/wppconnect-wa.js` (ver su archivo de licencia al lado).
