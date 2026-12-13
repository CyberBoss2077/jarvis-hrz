# Copia modificable de JARVIS-HRZ 4.0.2

Origen: `C:\Users\darre\AppData\Local\Programs\JARVIS-HRZ` (instalador Inno Setup 6.7.0).

## Por que esto funciona
`JARVIS-HRZ.exe` es un PyInstaller onedir (Python 3.11). Su archivo interno trae
5327 modulos de terceros, pero **cero** modulos de la app: `motor`, `memoria` y
`nucleo_jarvis` se cargan desde el disco, al lado del .exe. Por eso editar los
`.py` de estas carpetas cambia el comportamiento sin recompilar nada.

El unico codigo propio dentro del .exe es el script de arranque (`jarvis`, 11 KB
comprimido); si hay que tocarlo hace falta reconstruir con PyInstaller.

## Que hay aqui
- `motor/`, `memoria/`, `nucleo_jarvis/` -> codigo editable (139 archivos .py)
- `config/` -> `motor.json` y los `*.example.json`
- `_internal` -> junction al runtime instalado (no ocupa espacio, no se toca)
- `JARVIS-HRZ.exe` -> copia del lanzador

No se copio: `datos/` (base de datos y logs personales) ni `config/llaves.json`
(claves de API). Si necesitas las claves, copialas tu:

    copy "%LOCALAPPDATA%\Programs\JARVIS-HRZ\config\llaves.json" config\

## Como probar un cambio
Edita el .py, y ejecuta `JARVIS-HRZ.exe` desde esta carpeta.
Si rompes algo, el original sigue intacto en su carpeta de instalacion.
