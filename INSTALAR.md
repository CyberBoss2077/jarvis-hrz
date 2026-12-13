# Instalar VIERNES

## La forma recomendada: pegarle esto a Claude Code

Abre [Claude Code](https://claude.ai/code) y pega **todo** el bloque de abajo.
Él se encarga del resto: comprueba que tengas Python, descarga el programa,
instala lo que haga falta y te deja un acceso directo en el escritorio.

---

```
Quiero instalar VIERNES, un asistente de voz de código abierto para Windows.
Está en https://github.com/CyberBoss2077/jarvis-hrz

Haz esto por mí, en PowerShell, y ve contándome cada paso:

1. Comprueba si tengo Python 3.11 o superior (`py -3.12 --version`, `python --version`).
   Si no lo tengo, instálalo con: winget install -e --id Python.Python.3.12
   Después recarga el PATH, porque winget no lo actualiza en la sesión abierta.

2. Comprueba si tengo git. Si no: winget install -e --id Git.Git

3. Clona el repositorio en Documentos:
   git clone --depth 1 https://github.com/CyberBoss2077/jarvis-hrz.git "$env:USERPROFILE\Documents\VIERNES"
   Si la carpeta ya existe, haz `git pull` dentro en lugar de clonar.

4. Dentro de esa carpeta hay un script, `instalar.ps1`, que hace el resto
   (entorno virtual, dependencias y accesos directos). Ejecútalo:
   powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\Documents\VIERNES\instalar.ps1"
   Tarda varios minutos: son unas 40 librerías.

5. Cuando termine, dime si se creó el acceso directo "VIERNES" en mi escritorio.

Avisos importantes:
- NO descargues el .exe del apartado Releases. Windows 11 lo bloquea con el
  error 4551 (Smart App Control) por no tener firma digital. Instalando desde
  el código no pasa, porque quien ejecuta es python.exe, que sí está firmado.
- Si algún paso falla, muéstrame el error exacto y arréglalo antes de seguir.
- No modifiques el código del programa: solo instálalo.

Al terminar, dime en una línea cómo abrirlo y qué va a pedirme la primera vez.
```

---

Cuando acabe, abre **VIERNES** desde el acceso directo del escritorio. La
primera vez te pedirá una clave de Gemini: es gratis y la sacas en
[aistudio.google.com/apikey](https://aistudio.google.com/apikey).

## Sin Claude Code, a mano

Necesitas [Python 3.11+](https://www.python.org/downloads/) (marca **"Add
Python to PATH"** al instalarlo) y [Git](https://git-scm.com/downloads). Luego,
en PowerShell:

```powershell
git clone --depth 1 https://github.com/CyberBoss2077/jarvis-hrz.git "$env:USERPROFILE\Documents\VIERNES"
```

```powershell
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\Documents\VIERNES\instalar.ps1"
```

Eso crea el acceso directo. A partir de ahí no vuelves a tocar la terminal.

Para **actualizar** más adelante, ejecuta otra vez esa segunda línea.

## ¿Y el instalador .exe?

Existe, en [Releases](https://github.com/CyberBoss2077/jarvis-hrz/releases/latest),
pero **en muchos Windows 11 no se puede ejecutar**:

> Error 4551: Una directiva de Control de aplicaciones bloqueó este archivo.

Es *Smart App Control*, activado de fábrica en instalaciones limpias de Windows
11. Bloquea todo ejecutable sin firma digital, y firmar cuesta cientos de
dólares al año. Desactivarlo es **irreversible sin reinstalar Windows**, así que
no merece la pena: instala desde el código y listo.

El `.exe` sigue publicado porque en Windows 10, y en los Windows 11 que tienen
esa protección apagada, funciona perfectamente.

## Qué necesitas en cualquier caso

- **Windows 10 u 11.** El asistente controla ventanas, teclado y volumen: es un
  programa de Windows.
- **Una clave de Gemini**, gratis, en [aistudio.google.com/apikey](https://aistudio.google.com/apikey).
  Cada persona usa la suya.

Tus claves, tus cuentas y tu memoria se quedan en tu equipo. No se suben a
ninguna parte.
