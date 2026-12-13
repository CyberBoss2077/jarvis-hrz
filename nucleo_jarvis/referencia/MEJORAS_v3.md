# Mejoras aplicadas a VIERNES (paquetes 1 y 2)

Copia de trabajo. El original quedó guardado en `backups/ORIGINAL_JARVIS_*.zip`
y `backups/originales/main.py` (doble clic en `restaurar_original.bat` para volver).

## Paquete 1 — Sin silencios
- **Modelo de voz nuevo** (`models/gemini-3.8-live`). Si la cuenta no lo tiene o lo rechaza,
  vuelve **solo** al anterior (`gemini-2.5-flash-native-audio-preview-12-2025`) y sigue.
  Forzar uno: `"live_model": "models/..."` en `config/api_keys.json`.
- **Rellenar los silencios de las herramientas** (`core/fluidez.py`), con estilo VIERNES:
  - a los 0,7 s, si la herramienta sigue y VIERNES no ha dicho nada: confirmación con su voz
    ("Enseguida, señor.", "Consultando.", "Accediendo al sistema.")
  - tono suave de "procesando" a los 2,5 s y 11 s
  - avances a los 7 s y 16 s ("Sigue en curso, señor. Unos segundos más.", humor seco si tarda)
  - si la herramienta es instantánea o el modelo ya habló, no suena nada
  - suena por la misma cola que la voz del modelo: nunca se monta encima
  - apagar: `"fluidez": false` en `config/api_keys.json`
- Las frases se graban **solas** al minuto de arrancar (usa las llaves de Gemini; salta a la
  siguiente si una no tiene cupo de voz). Manual: `grabar_frases_espera.bat`.
  Quedan en `assets/frases_espera/<voz>/` — se pueden borrar las que no gusten y regrabar.

## Paquete 2 — Ojos en vivo (modo profesor)
- Herramienta nueva **`vista_en_vivo`** (`core/vision_vivo.py`): "mira mi pantalla",
  "guíame paso a paso", "prende la cámara", "deja de mirar".
- Manda la pantalla (hasta 1280 px, nítida para código y textos) o la cámara a la **misma**
  conversación en vivo: una imagen cuando algo cambia (máx. 1/s), una de control cada 8 s.
- Se apaga sola a los 20 min (cupo). La cámara antes no funcionaba (archivos vacíos).
- Arreglo de fondo: `_send_realtime` juntaba envíos del mismo tipo; con imágenes eso pegaba
  dos JPEG en uno (imagen dañada). Ahora las imágenes van siempre solas.

## Cambios en main.py (todos marcados con `[MEJORA]`)
1. Constantes del modelo + `_modelo_live()` / `_pasar_a_modelo_anterior()`.
2. `client.aio.live.connect(model=_modelo_live(), ...)`.
3. Rama nueva en el manejo de errores de conexión: si el modelo nuevo no existe, pasa al anterior.
4. Declaración de `vista_en_vivo` añadida a `TOOL_DECLARATIONS`.
5. `JarvisLive._iniciar_mejoras()` y `_enviar_imagen_vivo()`.
6. `_send_realtime` reescrito (audio agrupado igual que antes; imágenes solas).
7. Antes de `_despachar_tools`: `self._fluidez.herramienta_llamada(...)`.
8. Rama `vista_en_vivo` en `_execute_tool_inner`.

## Cómo probar
1. Iniciar VIERNES normal. En la consola debe salir `[FLUIDEZ] ... frases de espera`.
2. Pedir algo lento ("busca noticias de hoy"): debe decir "Enseguida, señor." al instante
   (o el tono, si las frases aún no están grabadas) y dar avances si tarda.
3. "Mira mi pantalla" → abrir cualquier programa → "¿qué estoy viendo?" / "guíame para…".
4. "Prende la cámara" → mostrar un objeto → "¿qué es esto?". "Deja de mirar" para apagar.
5. Si la consola dice que el modelo nuevo no está disponible, sigue con el anterior (normal).

## Ajustes tras la primera prueba (28-sep)
- **Interrumpir con la voz** (antes solo con la tecla/botón DETENER, porque el micrófono se
  cierra mientras VIERNES habla). Ahora se escucha localmente: si el usuario habla claramente por
  encima del eco durante ~0,3 s, VIERNES se calla, descarta lo que venía en camino y le llega lo
  que el usuario dijo. Umbral adaptativo al eco de cada equipo.
  Config: `"interrumpir_con_voz": false` para apagarlo; `"sensibilidad_interrupcion": 3.2`
  (por defecto 2.6; subirlo si se interrumpe solo con su propio eco, bajarlo si cuesta interrumpirlo).
  Con audífonos funciona perfecto; con parlantes muy altos puede requerir subir el valor.
- **Pantalla**: el modelo seguía pidiendo la herramienta vieja `screen_vision` (foto suelta a otro
  modelo, que además fallaba por tiempo). Ahora esa herramienta prende la vista EN VIVO y el
  modelo contesta mirando la imagen que le acaba de llegar. Volver a la clásica:
  `"screen_vision_clasico": true`.
- **Modelo nuevo**: rechazó la configuración (1007). Ahora primero reintenta en "modo compatible"
  (sin `output_audio_config`, compresión de contexto ni código de idioma) y solo si igual falla
  vuelve al modelo anterior. Se borra el handle de reanudación al cambiar (evita "Invalid session handle").

## Modelo nuevo: causa encontrada (probar_modelo_nuevo.bat)
- El modelo nuevo acepta TODO lo de VIERNES (71 herramientas, voz, idioma, compresión…).
  Lo único que rechazaba: los mensajes de texto que VIERNES manda con `send_client_content`
  **sin `role`** (`{"parts": [...]}`). El modelo anterior lo toleraba; el nuevo cierra con 1007.
- Arreglo en UN punto: al conectar, `_poner_rol_a_mensajes(session)` envuelve
  `send_client_content` y añade `role: "user"` a todo turno que no lo traiga (los 14 envíos
  de texto del código usan `turns=`, así que quedan cubiertos todos).

## Velocidad (28-sep, tarde)
- **Arranque rápido**: "LISTO" apenas conecta y abre el micrófono; las imágenes de noticias se
  precargan por detrás (antes se esperaba hasta 12 s por ellas).
- **Búsqueda web rápida** (`actions/web_search.py`): antes DuckDuckGo + un SEGUNDO modelo
  (OpenRouter) para resumir = ~7 s. Ahora los resultados limpios van directo al modelo de voz,
  que los cuenta él mismo. Caché de 10 min. Si hay `"tavily_api_key"` en la config, se usa
  primero (más rápido y con respuesta directa). Volver al resumen anterior: `"resumir_busquedas": true`.
- **Modelo**: por ahora forzado al anterior en config (`"live_model"`) porque al nuevo no le llega
  el audio del micrófono; con el modelo anterior el audio va EXACTAMENTE por la vía original.
  Se investiga con `probar_modelo_nuevo.bat` (incluye prueba de control con el modelo anterior).

## Modo profesor (pantalla y cámara)
- `vista_en_vivo` con `guiar=true` ("guíame", "enséñame", "acompáñame paso a paso"):
  VIERNES guía UN paso a la vez diciendo dónde está cada cosa, y cuando la pantalla cambia
  claramente (hizo el paso, abrió algo, salió un error) comenta POR SU CUENTA sin esperar
  pregunta: confirma, da el siguiente paso o avisa del error. Máx. 1 comentario cada 10 s,
  nunca mientras el usuario habla ni mientras VIERNES habla o trabaja.
- El puntero del mouse se dibuja en la imagen (círculo rojo): "mueva el mouse a la derecha".
- `modo=detalle`: una imagen más nítida (1920 px) para leer letra pequeña (código, errores).
- La cámara usa el mismo mecanismo ("prende la cámara y mira esto").

## Ventanita "VIERNES está viendo" (vista en vivo en pantalla)
- Al decir "mira mi pantalla" / "prende la cámara" aparece abajo a la derecha una ventanita
  estilo HUD con la imagen en vivo (~5 cuadros/s), punto rojo de "en vivo" y la etiqueta
  PROFESOR cuando está guiando. La cámara se ve en espejo, como en videollamada.
- Se arrastra por la barra, se agranda con doble clic o con el botón ⤢, y la X apaga la
  vista en vivo. Desaparece sola al decir "deja de mirar", a los 20 min o si falla la cámara.
- La ventanita NO gasta cupo: los fotogramas pequeños solo van a la interfaz; al modelo
  le siguen llegando imágenes solo cuando algo cambia (máx. 1/s).
- Archivos: `assets/vista_previa.js` (nuevo), una línea en `assets/interfaz.html`,
  métodos `vista_previa_*` y `cerrar_vista_en_vivo` en `ui/ui.py`, callback `previa` en
  `core/vision_vivo.py`, `_vision_previa` en `main.py`.
- Para quitarla: `"ventanita_vista": false` en `config/api_keys.json`.
- Solo se ve en la ventana principal (no en el widget compacto).

## Auditoría (28/09/2026)
- Todo compila; config válida; sin repositorio git en la carpeta (nada se puede subir).
- Probado en simulación: ventanita (pantalla, cámara, X, auto-apagado), frases de espera,
  interrupción por voz (voz sí corta; eco, golpes y aplausos no), búsquedas con caché.
- Arreglos: 1) la X de la ventanita ahora le avisa a VIERNES que ya no ve (antes podía seguir
  "viendo"); 2) si usted interrumpe, las frases de espera no vuelven a sonar; 3) "comparar"
  en búsquedas ya no pasa por otro modelo (~7 s menos); 4) fuente de noticias en el texto.

## Arreglo: "¿cómo estoy vestido?" no contestaba (28/09/2026)
- Causa: la herramienta vieja `screen_process` decía "no tienes visión sin esta herramienta… después
  quédate CALLADO". VIERNES la usaba con la cámara ya prendida y se quedaba mudo.
- Ahora `screen_process` (cámara o pantalla) también va a la vista en vivo y VIERNES responde él mismo.
- Cuando usted habla con la vista prendida, se manda una imagen de ESE momento.
- Los primeros cuadros negros de la cámara ya no se mandan; se espera la primera imagen con luz
  antes de que conteste.
- En la consola sale "[VISION] imagen #N enviada a VIERNES" para verificar que las imágenes llegan.

## Paquete 3 — Motor de Correo y Gmail Nativo (28/09/2026)
- **Cero fricción de Google Cloud:** Se eliminó la obligación de que los usuarios creen proyectos en Google Cloud Console, configuren pantallas de consentimiento OAuth o descarguen `credentials.json`.
- **IMAP / SMTP Nativo (`actions/gmail_control.py`):**
  - Lectura en tiempo real (<300 ms) vía `imap.gmail.com:993` (SSL).
  - Envío inmediato y respuestas con hilo vía `smtp.gmail.com:587` (TLS).
  - Búsqueda quirúrgica por remitente (`from:`), asunto (`subject:`) o palabras clave.
  - Soporte de archivos adjuntos.
- **Configuración en 60 segundos:** Solo requiere ingresar el correo y una Contraseña de Aplicación de 16 caracteres generada en `https://myaccount.google.com/apppasswords`.
- **Campos en `config/api_keys.json`:** `"gmail_user"` y `"gmail_app_password"`.
- **Referencias naturales por voz:** Mapeo de índices para órdenes tipo *"léeme el primer correo"*, *"léeme el correo 2"* o *"respóndele al último"*.
- **Retrocompatibilidad:** Si un usuario avanzado ya tenía su `google_credentials.json` y `google_token.json`, se conserva como vía secundaria automática.

## Arreglo: VIERNES "se pegaba" al prender la cámara (28/09/2026, noche)
- En el registro: tras prender la cámara, 9 s mudo y luego 23 s en contestar. Causa: la primera
  foto le llegaba MIENTRAS ejecutaba la orden (yo había puesto una espera ahí). Eso lo bloquea.
- Ahora: la orden responde al instante; nunca se mandan fotos mientras trabaja una herramienta
  ni mientras habla; la foto llega justo después como mensaje (imagen + pregunta, si la hay).
- "¿Cómo estoy vestido?" con la cámara apagada: dice "Déjeme ver, señor", prende la cámara y
  al segundo contesta mirando la foto.
- Copias de antes de este arreglo: backups/originales/main_antes_fix_camara.py y
  vision_vivo_antes_fix_camara.py.

## Paquete 4 — Auditoría Profunda, Anti-Eco y Optimización de Herramientas (28/09/2026)
- **Eliminación del bucle de auto-interrupción acústica (Anti-Eco):**
  - Causa detectada en `jarvis.log`: Cuando VIERNES hablaba por altavoces de laptop sin auriculares, el micrófono con ganancia AGC capturaba su propia voz. El umbral de barge-in (`minimo: 0.028, bloques: 15`) se disparaba en 240 ms, enviando audio a la nube y forzando al VAD de Google a responder `interrupted: True` (cortando la respuesta a mitad de frase 3 veces seguidas).
  - Solución: Calibración del piso de barge-in a `factor: 3.2, minimo: 0.045, bloques: 18`, permitiendo que el usuario interrumpa con voz clara sin que los altavoces disparen cancelaciones falsas.
- **Generación real de imágenes con IA (`actions/image_generation.py`):**
  - Antes: Archivo stub de 2 líneas devolviendo un mensaje estático sin generar nada.
  - Ahora: Generación real, gratuita e ilimitada vía Pollinations AI (motor Turbo/SDXL) con resolución configurable (1:1, 16:9, etc.), guardado en `~/Pictures/JARVIS_Generadas/` y proyección automática en el widget y chat de la UI.
- **Poda de herramientas fantasma (`tools_disabled` en `config/api_keys.json`):**
  - Desactivadas 6 herramientas sin backend real (`arca_invoice`, `tiktok_analyzer`, `social_media`, `flight_finder`, `codebase`, `desktop`).
  - Ahorro medido en tiempo real: **~1,550 tokens menos por turno** y reducción de ~300 ms en la latencia de respuesta de Gemini.
- **Módulo de cámara y video RTSP funcional (`actions/camera_bus.py`):**
  - Sustituido el stub huérfano por un backend real con OpenCV (`cv2.VideoCapture`) para capturar fotogramas y diagnosticar streams de video de webcams locales o cámaras IP / RTSP.
- **Controlador verídico de domótica (`actions/smart_home.py`):**
  - Reemplazado el string simulado `"Smart home devices updated."` por un cliente REST real para Home Assistant y una guía clara si no hay controladores vinculados.

## Paquete 5 — Eliminación de Cuellos de Botella, Poda Masiva de Tokens y Anti-Cuelgue (28/09/2026)
- **Watchdog Anti-Cuelgue para el Estado "Pensando" (`main.py`):**
  - Causa del bloqueo: `_marcar_procesando()` activaba `THINKING` ("Pensando") al terminar de hablar el usuario, pero carecía de temporizador de rescate. Si Gemini tardaba, el socket titubeaba o el modelo no emitía audio, VIERNES se quedaba congelado en "Pensando" indefinidamente.
  - Solución: Temporizador de rescate automático de 8.0s en `_marcar_procesando()`. Si tras 8s no hay audio ni herramientas en curso, se limpia la fase de chat y la esfera retorna al estado de escucha receptivo automáticamente.
- **Poda Masiva de Herramientas Duplicadas y Stubs (`config/api_keys.json`):**
  - Desactivadas 17 herramientas duplicadas o stubs pesados (`windows_settings`, `code_helper`, `dev_agent`, `auto_programmer`, `self_edit`, `file_processor`, `smart_file_organizer`, `unified_communications`, `proactive_automation`, `contextual_control`, `rules_engine`, `resolver_ejercicio`, `accessibility`, `accessibility_overlay`, `scheduler`, `goals`, `tareas`).
  - Reducción masiva de **~7,696 tokens por turno** (de 22.414 a 14.718 tokens de esquemas).
  - El contexto fijo cae a ~18.500 tokens, aligerando drásticamente el cálculo de atención de Gemini y eliminando la degradación de velocidad tras varias preguntas.
- **Recalibración de Compresión de Ventana de Contexto (`main.py`):**
  - Margen de disparo incrementado a `_fijo + 32.000` tokens con objetivo en `_fijo + 10.000`. Evita micro-compresiones repetitivas cada 3-4 turnos que congelaban el backend de Google durante segundos.
- **Blindaje contra Error API 1011 en Watchdog (`main.py`):**
  - Envoltura protegida de `send_client_content` con captura de excepciones y liberación limpia de la interfaz gráfica, evitando desconexiones abruptas del WebSocket por llamadas fuera de turno.



## Modelo de voz: vuelta a gemini-3.8-live (29/09/2026)
- `config/api_keys.json` tenía `"live_model"` forzado al modelo 2.5 (nota de "Velocidad (28-sep)").
- Medido con la configuración real de VIERNES (prompt + 46 herramientas), fin de la voz → primer audio:
  - `gemini-3.8-live`: 0,55 s (texto), 0,73 s (voz), 0,77 s (con imagen de la cámara). El audio
    del micrófono SÍ le llega por la vía nueva (`audio=` con `rate=16000`).
  - `gemini-2.5-flash-native-audio-preview-12-2025`: 1,6–3,5 s.
- Ahora `"live_model": "models/gemini-3.8-live"`. Si el servidor lo rechaza al conectar, VIERNES
  vuelve solo al 2.5 (y ya no lo hace por un error suelto a mitad de una conversación que funcionaba).
- Volver al anterior: `"live_model": "models/gemini-2.5-flash-native-audio-preview-12-2025"`.

## Paquete 6 — Calibración de Micrófono Físico y Supresión de Saludo Fantasma al Conectar (29/09/2026)
- **Calibración Hardware del Micrófono Realtek (`core/mic_gain.py`, `config/api_keys.json`):**
  - Causa del problema "VIERNES sordo": Medición física en el hardware de audio del usuario reveló ruido ambiental en ~0.0015 RMS y voz humana hablada normal en apenas ~0.0048 RMS. El umbral previo `UMBRAL_SILENCIO_VOZ = 0.007` trataba la voz real como silencio estricto, forzando ganancia 1.0x. El VAD de Gemini ignoraba ~0.0048 RMS como silencio, dejando a VIERNES mudo e insensible a la voz.
  - Corrección aplicada:
    - `UMBRAL_SILENCIO_VOZ` ajustado a `0.002` (voz > 0.002 se amplifica limpiamente; silencio real < 0.002 no mete soplido).
    - `GANANCIA_MAX` ampliada a `12.0x` (eleva 0.0048 RMS a ~0.055 RMS objetivo, activando el VAD de Gemini al milisegundo).
- **Eliminación del Saludo Fantasma al Conectar (`main.py`):**
  - Causa: `_seed_time_context()` enviaba un `send_client_content` con `turn_complete=False` nada más abrir el WebSocket. En Gemini Live, enviar texto de turno de cliente forzaba una respuesta hablada espontánea («Buenos días, jefe.») sin turno cerrado, bloqueando la compuerta de audio.
  - Corrección: Eliminado el turno de cliente sintético al arranque. La hora, fecha, huso horario y saludo ya están inyectados de forma autorizada y precisa dentro de `system_instruction`.
- **Actualización de Gateway y API Key para Generación de Imágenes (`actions/image_generation.py`):**
  - Adaptado a la API 2026 de Pollinations con soporte de token de autenticación (`pollinations_api_key`), fallback a modelo `sana` y mensajes explicativos sin fallos 401/402.
