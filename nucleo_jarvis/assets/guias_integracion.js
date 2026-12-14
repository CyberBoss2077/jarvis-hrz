// ============================================================
//  Guías de integración: Google, Telegram y GitHub.
//  Modal ancho a pantalla completa con índice lateral, tabla de
//  campos (qué va en cada casillero), valores copiables, links
//  directos a cada consola y los errores más comunes.
// ============================================================
(function () {
  'use strict';

  // ---------- Helpers de armado (para no repetir HTML) ----------

  function esc(s) {
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  /** Valor exacto para copiar y pegar en un formulario externo. */
  function valor(v) {
    return '<div class="guia-valor"><code>' + esc(v) + '</code>' +
      '<button type="button" class="guia-copy" data-copy="' + esc(v) + '">Copiar</button></div>';
  }

  /** Botón que abre una URL en el navegador del sistema. */
  function link(url, label) {
    return '<button type="button" class="guia-link" data-url="' + esc(url) + '">' +
      '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" ' +
      'stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>' +
      '<polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>' + esc(label) + '</button>';
  }

  function links() {
    return '<div class="guia-links">' + Array.prototype.slice.call(arguments).join('') + '</div>';
  }

  /**
   * Tabla "campo → qué poner". filas: [nombre, estado, contenido]
   * estado: 'req' | 'opt' | '' (sin etiqueta)
   */
  function tabla(filas, encabezado) {
    var head = encabezado || ['Campo', 'Qué poner exactamente'];
    var html = '<table class="guia-campos"><thead><tr><th>' + esc(head[0]) +
      '</th><th>' + esc(head[1]) + '</th></tr></thead><tbody>';
    filas.forEach(function (f) {
      var badge = '';
      if (f[1] === 'req') badge = '<span class="campo-req obligatorio">Obligatorio</span>';
      else if (f[1] === 'opt') badge = '<span class="campo-req opcional">Opcional</span>';
      html += '<tr><td>' + f[0] + badge + '</td><td>' + f[2] + '</td></tr>';
    });
    return html + '</tbody></table>';
  }

  function aviso(tipo, titulo, html) {
    return '<div class="guia-aviso ' + tipo + '"><span class="guia-aviso-titulo">' +
      esc(titulo) + '</span>' + html + '</div>';
  }

  function lista(items) {
    return '<ul>' + items.map(function (i) { return '<li>' + i + '</li>'; }).join('') + '</ul>';
  }

  // ---------- Íconos ----------

  var ICONOS = {
    google: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z" fill="#4285F4"/><path d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" fill="#34A853"/><path d="M5.84 14.1c-.22-.66-.35-1.36-.35-2.1s.13-1.44.35-2.1V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l3.66-2.83z" fill="#FBBC05"/><path d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.83c.87-2.6 3.3-4.52 6.16-4.52z" fill="#EA4335"/></svg>',
    telegram: '<svg viewBox="0 0 24 24" fill="#0088cc"><path d="M11.944 0A12 12 0 0 0 0 12a12 12 0 0 0 12 12 12 12 0 0 0 12-12A12 12 0 0 0 12 0a12 12 0 0 0-.056 0zm4.962 7.224c.1-.002.321.023.465.14a.506.506 0 0 1 .171.325c.016.093.036.306.02.472-.18 1.898-.962 6.502-1.36 8.627-.168.9-.499 1.201-.82 1.23-.696.065-1.225-.46-1.9-.902-1.056-.693-1.653-1.124-2.678-1.8-1.185-.78-.417-1.21.258-1.91.177-.184 3.247-2.977 3.307-3.23.007-.032.014-.15-.056-.212s-.174-.041-.249-.024c-.106.024-1.793 1.14-5.061 3.345-.48.33-.913.49-1.302.48-.428-.008-1.252-.241-1.865-.44-.752-.245-1.349-.374-1.297-.789.027-.216.325-.437.893-.663 3.498-1.524 5.83-2.529 6.998-3.014 3.332-1.386 4.025-1.627 4.476-1.559z"/></svg>',
    github: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 .5C5.73.5.5 5.73.5 12c0 5.08 3.29 9.39 7.86 10.91.58.11.79-.25.79-.56v-1.97c-3.2.7-3.88-1.54-3.88-1.54-.52-1.33-1.27-1.68-1.27-1.68-1.04-.71.08-.7.08-.7 1.15.08 1.76 1.18 1.76 1.18 1.03 1.76 2.7 1.25 3.36.96.1-.75.4-1.25.73-1.54-2.55-.29-5.24-1.28-5.24-5.69 0-1.26.45-2.29 1.18-3.1-.12-.29-.51-1.46.11-3.05 0 0 .96-.31 3.15 1.18a10.9 10.9 0 0 1 5.74 0c2.18-1.49 3.14-1.18 3.14-1.18.63 1.59.24 2.76.12 3.05.74.81 1.18 1.84 1.18 3.1 0 4.42-2.69 5.39-5.25 5.68.41.36.78 1.06.78 2.14v3.17c0 .31.21.68.8.56A11.5 11.5 0 0 0 23.5 12C23.5 5.73 18.27.5 12 .5z"/></svg>'
  };

  // ---------- Definición de las guías ----------

  var GUIAS = {};

  // ==========================================================
  //  GOOGLE (Gmail + Calendar)
  // ==========================================================
  GUIAS.google = {
    titulo: 'Gmail y Calendar',
    subtitulo: 'Conecta una o varias cuentas con una contraseña de aplicación (unos 2 minutos por cuenta)',
    icono: ICONOS.google,
    nota: 'Sin Google Cloud, sin archivos JSON y sin pantallas de permisos. Solo tu correo y un código de 16 letras.',
    intro: {
      html: 'VIERNES se conecta a tu Gmail y a tu Google Calendar como lo haría un programa de correo (Outlook, Thunderbird): ' +
        'entra con tu <b>correo</b> y una <b>contraseña de aplicación</b>, un código de 16 letras que Google crea ' +
        'solo para VIERNES.<br><br>' +
        '<b>Por qué es seguro:</b> no es tu contraseña de Google. Sirve para el correo y el calendario, no para entrar al resto ' +
        'de tu cuenta y la puedes borrar cuando quieras desde Google; en ese momento VIERNES deja de tener acceso. ' +
        'Se guarda solo en tu PC.',
      chips: ['Cuenta de Google', 'Gratis', '2 minutos', 'Se revoca cuando quieras']
    },
    pasos: [
      {
        id: '2fa',
        titulo: '1. Ten activa la verificación en dos pasos',
        html:
          '<p>Google solo permite crear contraseñas de aplicación si tu cuenta tiene la <b>verificación en dos pasos</b> ' +
          'activada. Si ya la tienes (te pide un código o una confirmación en el celular al iniciar sesión), salta al paso 2.</p>' +
          links(link('https://myaccount.google.com/signinoptions/two-step-verification', 'Abrir verificación en 2 pasos'))
      },
      {
        id: 'apppass',
        titulo: '2. Crea la contraseña de aplicación',
        html:
          '<p>En la ventana de Google de VIERNES pulsa <b>Crear contraseña</b> (o usa el enlace de abajo). Google te puede ' +
          'pedir que vuelvas a iniciar sesión.</p>' +
          tabla([
            ['Nombre de la app', 'req', 'Escribe <code>VIERNES</code> y pulsa <b>Crear</b>.'],
            ['Código de 16 letras', 'req', 'Google lo muestra una sola vez (ej.: <code>abcd efgh ijkl mnop</code>). Cópialo antes de cerrar.']
          ]) +
          aviso('info', 'Si lo pierdes', 'No pasa nada: bórralo en esa misma página y crea otro.') +
          links(link('https://myaccount.google.com/apppasswords', 'Abrir contraseñas de aplicación'))
      },
      {
        id: 'conectar',
        titulo: '3. Pégala en VIERNES, prueba y guarda',
        html:
          '<p>En la ventana de Google escribe tu correo de Gmail y pega el código de 16 letras ' +
          '(los espacios se quitan solos). Pulsa <b>Probar conexión</b>: VIERNES entra a tu bandeja para comprobarlo. ' +
          'Si sale bien, pulsa <b>Añadir cuenta</b>. La misma contraseña conecta también su <b>Google Calendar</b>.</p>' +
          aviso('ok', 'Listo', 'Ya puedes decirle: <i>«Viernes, lee mis correos»</i>, <i>«envía un correo a…»</i>, <i>«¿qué tengo mañana?»</i> o <i>«agéndame una reunión el viernes a las 3»</i>.')
      },
      {
        id: 'varias',
        titulo: '4. Más de una cuenta (opcional)',
        html:
          '<p>Repite los pasos 2 y 3 con cada cuenta (cada una necesita su propia contraseña de aplicación). Ponle un ' +
          '<b>nombre corto</b> («Trabajo», «Personal») para nombrarla por voz. Al leer correos o la agenda VIERNES revisa ' +
          'todas; para enviar o crear eventos usa la <b>principal</b>, salvo que digas otra: <i>«envíalo desde el correo del trabajo»</i>. ' +
          'En la lista de cuentas puedes cambiar la principal o apagar el calendario de una cuenta.</p>'
      },
      {
        id: 'quitar',
        titulo: '5. Para desconectarlo',
        html:
          '<p>En la lista de cuentas pulsa <b>Quitar</b> (o <b>Quitar todas las cuentas</b> abajo). Si además quieres cortar el acceso desde Google, ' +
          'borra la contraseña «VIERNES» en la página de contraseñas de aplicación.</p>'
      }
    ],
    errores: [
      ['La prueba dice «credenciales inválidas»',
        'Revisa el correo y que el código sea la contraseña de aplicación de 16 letras, no tu contraseña normal de Google. Si dudas, borra la de «VIERNES» en Google y crea otra.'],
      ['No me aparece «Contraseñas de aplicaciones» en Google',
        'Falta activar la verificación en dos pasos (paso 1). Si tu cuenta es del trabajo o del colegio, puede que el administrador lo tenga bloqueado: usa una cuenta personal de Gmail.'],
      ['No se pudo conectar con el servidor de correo',
        'Revisa tu conexión a internet y que ningún antivirus o firewall bloquee los puertos 993 (leer) y 587 (enviar).']
    ]
  };

  // ==========================================================
  //  TELEGRAM
  // ==========================================================
  GUIAS.telegram = {
    titulo: 'Telegram — Bot personal',
    subtitulo: 'Crear el bot con @BotFather, obtener el token y autorizar solo tus chats',
    icono: ICONOS.telegram,
    nota: 'Se hace en unos 3 minutos. No requiere cuenta de desarrollador ni tarjeta.',
    intro: {
      html: 'Con esto puedes hablarle a VIERNES desde el celular, esté donde estés, como si fuera un chat más. ' +
        'Necesitas dos datos: el <b>token del bot</b> (lo da Telegram) y tu <b>chat ID</b> ' +
        '(para que solo tú puedas usarlo).<br><br>' +
        'El bot corre desde tu máquina: los mensajes van de Telegram a tu VIERNES local. ' +
        'Si apagas la app, el bot deja de responder.',
      chips: ['Cuenta de Telegram', 'Gratis', '~3 minutos', 'Funciona desde el celular']
    },
    pasos: [
      {
        id: 'botfather',
        titulo: 'Crear el bot con @BotFather',
        html:
          '<p>Abre Telegram (celular o escritorio), busca <b>@BotFather</b> en el buscador y abre el chat. ' +
          'Es la cuenta oficial de Telegram para crear bots, tiene el tilde azul de verificado.</p>' +
          '<p>Envía el comando:</p>' +
          valor('/newbot') +
          '<p>BotFather te va a hacer dos preguntas, en este orden:</p>' +
          tabla([
            ['Nombre del bot (name)', 'req', 'El nombre visible en el chat. Puede tener espacios, mayúsculas y acentos. Ej: <code>VIERNES</code>.'],
            ['Usuario del bot (username)', 'req', 'El identificador único. Tiene que terminar en <b>bot</b> y no puede repetirse con uno existente. Ej: <code>jarvis_de_juan_bot</code>. Si te dice que está tomado, prueba otra variante.']
          ], ['Lo que te pregunta', 'Qué responder']) +
          links(link('https://t.me/BotFather', 'Abrir @BotFather en Telegram')) +
          aviso('info', 'Si te dice "Sorry, this username is already taken"',
            'Ese usuario ya existe. Agrégale algo tuyo: tu nombre, un número, un guión bajo. ' +
            'El username no se puede cambiar después, así que elige uno que te guste.')
      },
      {
        id: 'token',
        titulo: 'Copiar el token y pegarlo en VIERNES',
        html:
          '<p>Cuando termines, BotFather te contesta con un mensaje que incluye una línea tipo ' +
          '<i>"Use this token to access the HTTP API"</i> y abajo el token.</p>' +
          tabla([
            ['Formato del token', '', 'Números, dos puntos, y una cadena larga de letras y números. Ej: <code>8123456789:AAH_xxxxxxxxxxxxxxxxxxxxxxxxxxxxx</code>.'],
            ['Dónde pegarlo', 'req', 'Panel de Telegram de VIERNES, campo <b>Token del Bot</b>.'],
            ['Cuidado al copiar', '', 'Copia la línea completa, sin espacios antes ni después, y sin cortar los dos puntos. En Telegram puedes tocar el token para copiarlo de una.']
          ], ['Dato', 'Detalle']) +
          aviso('critico', 'El token es la llave del bot',
            'Cualquiera que lo tenga puede controlar tu bot y leer los mensajes que le llegan. ' +
            'No lo pegues en foros ni capturas de pantalla. Si se filtró, mándale <code>/revoke</code> ' +
            'a BotFather: te da un token nuevo y el viejo deja de funcionar.')
      },
      {
        id: 'chatid',
        titulo: 'Obtener tu chat ID y autorizarte',
        html:
          '<p>El chat ID es el número que identifica tu conversación. Sirve para que el bot le responda ' +
          'solo a ti y no a cualquiera que lo encuentre buscando en Telegram.</p>' +
          '<p>Guarda primero el token en VIERNES (así el bot arranca), después abre el chat de tu bot ' +
          'en Telegram y envíale:</p>' +
          valor('/id') +
          '<p>Te va a contestar con tu número. Cópialo y pégalo en el campo <b>Chat IDs autorizados</b>.</p>' +
          tabla([
            ['Formato del ID', '', 'Un número entero, normalmente de 9 o 10 dígitos. Ej: <code>123456789</code>. Los grupos tienen ID negativo, ej: <code>-1001234567890</code>.'],
            ['Varios usuarios', 'opt', 'Separá los IDs con comas: <code>123456789, 987654321</code>. Cada persona tiene que enviarle <code>/id</code> al bot y pasarte su número.'],
            ['Usar en un grupo', 'opt', 'Agrega el bot al grupo, envía <code>/id</code> dentro del grupo y usa ese ID negativo.'],
            ['Dejarlo vacío', '', '<b>No recomendado.</b> Cualquiera que encuentre tu bot podría darle órdenes a tu VIERNES: leer tus correos, abrir programas, tocar archivos.']
          ], ['Dato', 'Detalle']) +
          aviso('critico', 'Por qué conviene siempre poner tu ID',
            'El bot tiene el mismo poder que tú escribiendo en VIERNES. Con la lista vacía, ' +
            'cualquier persona que dé con el nombre de tu bot queda habilitada. ' +
            'Pon tu ID y quédate tranquilo.')
      },
      {
        id: 'activar',
        titulo: 'Guardar, activar y probar',
        html:
          '<p>Con el token y tu chat ID cargados, aprieta <b>Guardar y activar</b>. ' +
          'VIERNES verifica el token contra Telegram y arranca el bot.</p>' +
          tabla([
            ['Punto verde + "Bot activo"', '', 'Todo listo, ya puedes escribirle.'],
            ['Punto amarillo', '', 'El token se guardó pero el bot no arrancó. Revisa que no haya otra instancia de VIERNES corriendo con el mismo token.'],
            ['Punto rojo o "Token inválido"', '', 'El token está mal copiado. Vuelve a copiarlo de BotFather, completo.']
          ], ['Estado en el panel', 'Qué significa']) +
          '<p style="margin-top:12px;">Desde el celular, abre el chat de tu bot y escríbele algo como ' +
          '<i>"qué hora es"</i> o <i>"resúmeme mis correos"</i>. Los mensajes también aparecen en el ' +
          'chat fijo de <b>Telegram</b> en la barra lateral de VIERNES.</p>'
      },
      {
        id: 'comandos',
        titulo: 'Comandos disponibles en el chat',
        html:
          '<p>Puedes escribir normalmente, sin comandos: el bot mantiene el hilo de la conversación. ' +
          'Estos comandos están disponibles para casos puntuales:</p>' +
          tabla([
            ['<code>/start</code>', '', 'Mensaje de bienvenida. Si no estás autorizado, te muestra tu chat ID para que lo pidas.'],
            ['<code>/id</code>', '', 'Devuelve tu chat ID. Funciona incluso sin estar autorizado.'],
            ['<code>/reset</code>', '', 'Borra el contexto de la conversación y empieza de cero.'],
            ['<code>/help</code>', '', 'Lista los comandos.']
          ], ['Comando', 'Qué hace']) +
          aviso('info', 'Opcional: registrar los comandos en el menú de Telegram',
            'Si quieres que aparezcan en el menú del chat, mándale <code>/setcommands</code> a BotFather, ' +
            'elige tu bot y pega esto:<br>' +
            '<code>start - iniciar</code><br><code>reset - borrar el contexto</code><br>' +
            '<code>id - ver mi chat id</code><br><code>help - ayuda</code>')
      }
    ],
    errores: [
      ['El bot no responde nada',
        'Casi siempre es que VIERNES está cerrado. El bot corre desde tu máquina, no en la nube: ' +
        'si la app no está abierta, no hay quien conteste. Verifica también que el estado del ' +
        'panel esté en verde.'],
      ['Responde "Este es un bot privado de VIERNES"',
        'Tu chat ID no está en la lista de autorizados. Copia el número que te muestra ese mismo ' +
        'mensaje y pégalo en <b>Chat IDs autorizados</b>, después guarda de nuevo.'],
      ['401 Unauthorized / Token inválido',
        'El token está mal copiado o lo revocaste desde BotFather. Pídele el token de nuevo con ' +
        '<code>/mybots</code> → tu bot → <i>API Token</i>.'],
      ['409 Conflict: terminated by other getUpdates request',
        'Hay dos procesos usando el mismo token a la vez: otra instancia de VIERNES abierta, ' +
        'o el bot corriendo en otra máquina. Telegram solo permite uno. Cierra el otro y reintenta.'],
      ['Contesta cosas de otra conversación',
        'El contexto del chat quedó mezclado. Mándale <code>/reset</code> y arranca limpio.']
    ]
  };

  // ==========================================================
  //  GITHUB
  // ==========================================================
  GUIAS.github = {
    titulo: 'GitHub — Token de acceso',
    subtitulo: 'Generar un Personal Access Token con los permisos justos para que VIERNES trabaje en tus repos',
    icono: ICONOS.github,
    nota: 'Se hace en unos 5 minutos. Anota la fecha de vencimiento del token.',
    intro: {
      html: 'Con un token, VIERNES puede clonar repos, hacer commits y push, crear ramas, abrir Pull Requests, ' +
        'crear repositorios nuevos y leer o escribir archivos directamente.<br><br>' +
        'GitHub tiene dos tipos de token: los <b>fine-grained</b> (nuevos, permisos por repositorio) y los ' +
        '<b>classic</b> (viejos, permisos amplios). Los dos funcionan con VIERNES. ' +
        'Los fine-grained son más seguros; los classic son más simples si tienes muchos repos.',
      chips: ['Cuenta de GitHub', 'Gratis', '~5 minutos', 'El token vence y hay que renovarlo']
    },
    pasos: [
      {
        id: 'donde',
        titulo: 'Llegar a la pantalla de tokens',
        html:
          '<p>Ruta completa dentro de GitHub, por si prefieres navegarla a mano:</p>' +
          '<p><b>Foto de perfil</b> (arriba a la derecha) → <b>Settings</b> → baja hasta el final del menú ' +
          'izquierdo → <b>Developer settings</b> → <b>Personal access tokens</b>.</p>' +
          tabla([
            ['Fine-grained tokens', '', '<b>Recomendado.</b> Eliges exactamente a qué repos accede y con qué permisos. Si el token se filtra, el daño es limitado.'],
            ['Tokens (classic)', '', 'Más simple: un scope <code>repo</code> y accede a todos tus repositorios. Útil si trabajas con muchos repos y no quieres ir eligiendo.']
          ], ['Tipo de token', 'Cuándo usarlo']) +
          links(
            link('https://github.com/settings/personal-access-tokens/new', 'Crear token fine-grained'),
            link('https://github.com/settings/tokens/new', 'Crear token classic')
          )
      },
      {
        id: 'fine-grained',
        titulo: 'Opción A — Token fine-grained (recomendado)',
        html:
          '<p>Completa el formulario con estos valores:</p>' +
          tabla([
            ['Token name', 'req', 'Un nombre para reconocerlo después. Ej: <code>VIERNES</code>.'],
            ['Resource owner', 'req', 'Tu propio usuario. Si vas a trabajar con repos de una organización, elige la organización (puede requerir aprobación de un admin).'],
            ['Description', 'opt', 'Ej: <code>Token usado por VIERNES para commits y PRs</code>.'],
            ['Expiration', 'req', '<b>90 días</b> es un buen equilibrio. Puedes usar <i>Custom</i> o <i>No expiration</i>, pero un token sin vencimiento es un riesgo si se filtra.'],
            ['Repository access', 'req', 'Elige <b>Only select repositories</b> y marca los repos donde quieres que VIERNES trabaje. <b>All repositories</b> también funciona pero da acceso a todo.']
          ]) +
          '<p style="margin-top:14px;">Después, en <b>Permissions</b> → <b>Repository permissions</b>, ' +
          'pon estos accesos. Los que no figuran acá déjalos en <i>No access</i>:</p>' +
          tabla([
            ['Contents', 'req', '<b>Read and write.</b> Es el permiso central: clonar, leer archivos, hacer commits, push, crear ramas.'],
            ['Metadata', 'req', '<b>Read-only.</b> GitHub lo marca solo y no se puede desmarcar cuando activas Contents.'],
            ['Pull requests', 'req', '<b>Read and write.</b> Para abrir, listar y comentar Pull Requests.'],
            ['Issues', 'opt', '<b>Read and write.</b> Solo si quieres que VIERNES cree y liste issues.'],
            ['Administration', 'opt', '<b>Read and write.</b> Necesario únicamente si quieres que VIERNES <b>cree o elimine repositorios</b>. Si no, déjalo en No access.'],
            ['Workflows', 'opt', '<b>Read and write.</b> Solo si vas a tocar archivos dentro de <code>.github/workflows</code>.']
          ], ['Permiso', 'Valor a elegir']) +
          aviso('atencion', 'Ojo con "Only select repositories" y crear repos nuevos',
            'Un token fine-grained limitado a repos específicos no puede crear repositorios nuevos, ' +
            'porque el repo todavía no existe para seleccionarlo. Si quieres que VIERNES cree repos, ' +
            'usa un token classic con scope <code>repo</code>, o un fine-grained sobre ' +
            '<i>All repositories</i> con permiso <b>Administration: Read and write</b>.') +
          '<p style="margin-top:12px;">Aprieta <b>Generate token</b> al final del formulario.</p>'
      },
      {
        id: 'classic',
        titulo: 'Opción B — Token classic',
        html:
          '<p>Más rápido de configurar. En el formulario marca las casillas de scopes:</p>' +
          tabla([
            ['Note', 'req', 'El nombre del token. Ej: <code>VIERNES</code>.'],
            ['Expiration', 'req', '<b>90 days</b> recomendado.'],
            ['<code>repo</code>', 'req', 'Marca la casilla <b>padre</b>: se activan todas las de abajo. Cubre clonar, commits, push, ramas, PRs, issues y crear repositorios.'],
            ['<code>workflow</code>', 'opt', 'Solo si vas a modificar GitHub Actions.'],
            ['<code>delete_repo</code>', 'opt', 'Solo si quieres habilitar el borrado de repositorios. VIERNES pide confirmación explícita antes de borrar, pero si no lo necesitas, mejor no darlo.'],
            ['Todo el resto', '', 'Déjalo sin marcar. <code>admin:org</code>, <code>gist</code>, <code>user</code> y compañía no hacen falta.']
          ], ['Campo / Scope', 'Qué hacer']) +
          aviso('info', 'Diferencia clave con el fine-grained',
            'Un token classic con <code>repo</code> accede a <b>todos</b> tus repositorios privados, ' +
            'presentes y futuros. Es cómodo, pero si se filtra el alcance es total. ' +
            'Por eso conviene ponerle vencimiento.')
      },
      {
        id: 'guardar',
        titulo: 'Copiar el token y pegarlo en VIERNES',
        html:
          aviso('critico', 'GitHub te muestra el token una sola vez',
            'Cuando sales de esa página no lo puedes volver a ver. Cópialo apenas aparece. ' +
            'Si lo perdiste, no pasa nada grave: borra ese token y genera uno nuevo.') +
          tabla([
            ['Fine-grained', '', 'Empieza con <code>github_pat_</code> y es bastante largo.'],
            ['Classic', '', 'Empieza con <code>ghp_</code> seguido de unos 36 caracteres.'],
            ['Dónde pegarlo', 'req', 'Panel de GitHub de VIERNES, campo <b>Token de GitHub</b>, y aprieta <b>Guardar token</b>.']
          ], ['Dato', 'Detalle']) +
          '<p style="margin-top:12px;">Si el token es válido, el panel muestra <b>Conectado como @tuusuario</b>. ' +
          'VIERNES lo verifica consultando tu perfil en la API de GitHub.</p>' +
          aviso('info', 'Anótate cuándo vence',
            'Cuando el token expire, VIERNES va a devolver errores 401. GitHub te avisa por mail unos ' +
            'días antes. Para renovarlo entra al token en GitHub, aprieta <b>Regenerate</b> y pega el nuevo acá.')
      },
      {
        id: 'usar',
        titulo: 'Qué le puedes pedir a VIERNES',
        html:
          '<p>Con el token cargado, alcanza con pedirlo en lenguaje natural:</p>' +
          lista([
            '<i>"Clona mi repo tal en la carpeta de proyectos"</i>',
            '<i>"Muéstrame el estado de git y haz commit de los cambios"</i>',
            '<i>"Crea una rama nueva y súbela"</i>',
            '<i>"Abrime un Pull Request de esta rama a main"</i>',
            '<i>"Lístame mis repositorios más recientes"</i>',
            '<i>"Crea un repositorio privado nuevo llamado tal"</i>',
            '<i>"Leeme el README de tal repo"</i>'
          ]) +
          aviso('atencion', 'Sobre las operaciones destructivas',
            'Borrar un repositorio pide confirmación explícita antes de ejecutarse. ' +
            'Si prefieres cerrar la puerta del todo, no le des el permiso <b>Administration</b> ' +
            '(fine-grained) ni el scope <code>delete_repo</code> (classic).')
      }
    ],
    errores: [
      ['401 Bad credentials',
        'El token está mal copiado, venció, o lo revocaste. Verifica que copiaste la cadena completa ' +
        'sin espacios. Si venció, regenéralo en GitHub y pega el nuevo.'],
      ['403 Resource not accessible by personal access token',
        'El token no tiene el permiso necesario para esa operación. Lo más habitual: falta ' +
        '<b>Contents: Read and write</b> para pushear, o <b>Pull requests: Read and write</b> ' +
        'para abrir PRs. Edita el token y agrega el permiso.'],
      ['404 Not Found en un repo que sí existe',
        'Es un repo privado que no está en la lista de <i>Only select repositories</i> de tu token ' +
        'fine-grained. Edita el token y agrega ese repositorio.'],
      ['No puedo crear repositorios',
        'Token fine-grained limitado a repos específicos. Usa un classic con scope <code>repo</code>, ' +
        'o un fine-grained sobre <i>All repositories</i> con <b>Administration: Read and write</b>.'],
      ['Token pending approval / no funciona con repos de la organización',
        'Las organizaciones pueden exigir que un admin apruebe los tokens fine-grained. ' +
        'Pídele al dueño de la organización que lo apruebe en <i>Settings → Personal access tokens</i>.'],
      ['El push falla con "Authentication failed" aunque el token esté guardado',
        'Puede haber credenciales viejas de Git cacheadas en Windows. Abre el Administrador de ' +
        'credenciales de Windows, borra las entradas de <code>git:https://github.com</code> y reintenta.']
    ]
  };

  // ==========================================================
  //  Render y comportamiento del modal
  // ==========================================================

  var _guiaActiva = null;

  function _el(id) { return document.getElementById(id); }

  /** Abre una URL en el navegador del sistema (vía pywebview). */
  function _abrirUrl(url) {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.open_url_in_browser) {
      window.pywebview.api.open_url_in_browser(url);
    } else {
      window.open(url, '_blank', 'noopener');
    }
  }

  function _copiar(texto, btn) {
    var ok = function () {
      var prev = btn.textContent;
      btn.textContent = 'Copiado';
      btn.style.color = '#22c55e';
      btn.style.borderColor = 'rgba(34,197,94,0.5)';
      setTimeout(function () {
        btn.textContent = prev;
        btn.style.color = '';
        btn.style.borderColor = '';
      }, 1400);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(texto).then(ok).catch(function () { _copiarFallback(texto, ok); });
    } else {
      _copiarFallback(texto, ok);
    }
  }

  function _copiarFallback(texto, cb) {
    try {
      var ta = document.createElement('textarea');
      ta.value = texto;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
      cb();
    } catch (e) { /* sin portapapeles disponible */ }
  }

  /** Construye el índice lateral y el contenido de la guía indicada. */
  function _render(clave) {
    var g = GUIAS[clave];
    if (!g) return;
    _guiaActiva = clave;

    _el('guiaIcono').innerHTML = g.icono;
    _el('guiaTitulo').textContent = g.titulo;
    _el('guiaSubtitulo').textContent = g.subtitulo;
    _el('guiaNota').textContent = g.nota || '';

    // ---- Índice ----
    var indice = _el('guiaIndice');
    indice.innerHTML = '<div class="guia-indice-titulo">Pasos</div>';
    g.pasos.forEach(function (p, i) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'guia-indice-item';
      b.dataset.target = 'guia-paso-' + p.id;
      b.innerHTML = '<span class="guia-indice-num">' + (i + 1) + '</span><span>' + esc(p.titulo) + '</span>';
      indice.appendChild(b);
    });
    if (g.errores && g.errores.length) {
      var be = document.createElement('button');
      be.type = 'button';
      be.className = 'guia-indice-item';
      be.dataset.target = 'guia-errores';
      be.innerHTML = '<span class="guia-indice-num">!</span><span>Errores comunes</span>';
      indice.appendChild(be);
    }

    // ---- Contenido ----
    var html = '';
    if (g.intro) {
      html += '<div class="guia-intro">' + g.intro.html;
      if (g.intro.chips && g.intro.chips.length) {
        html += '<div class="guia-intro-meta">' + g.intro.chips.map(function (c) {
          return '<span class="guia-chip">' + esc(c) + '</span>';
        }).join('') + '</div>';
      }
      html += '</div>';
    }

    g.pasos.forEach(function (p, i) {
      html += '<section class="guia-paso" id="guia-paso-' + p.id + '">' +
        '<span class="guia-paso-num">' + (i + 1) + '</span>' +
        '<h3>' + esc(p.titulo) + '</h3>' + p.html + '</section>';
    });

    if (g.errores && g.errores.length) {
      html += '<section id="guia-errores" style="margin-top:8px;padding-top:22px;border-top:1px solid var(--border);">' +
        '<h3 style="font-size:14px;font-weight:600;color:var(--white);margin-bottom:12px;">Errores comunes y cómo resolverlos</h3>';
      g.errores.forEach(function (e) {
        html += '<div class="guia-error"><span class="guia-error-code">' + esc(e[0]) + '</span>' + e[1] + '</div>';
      });
      html += '</section>';
    }

    _el('guiaContenidoInner').innerHTML = html;
    _marcarActivo();
  }

  /** Resalta en el índice el paso visible según el scroll. */
  function _marcarActivo() {
    var cont = _el('guiaContenido');
    if (!cont) return;
    var items = _el('guiaIndice').querySelectorAll('.guia-indice-item');
    var actual = null;
    items.forEach(function (it) {
      var sec = document.getElementById(it.dataset.target);
      if (sec && sec.getBoundingClientRect().top - cont.getBoundingClientRect().top <= 90) {
        actual = it;
      }
    });
    if (!actual && items.length) actual = items[0];
    items.forEach(function (it) { it.classList.toggle('activo', it === actual); });
  }

  /** API pública: abre el modal con la guía pedida. */
  function abrirGuia(clave) {
    if (!GUIAS[clave]) return;
    var ov = _el('guiaOverlay');
    if (!ov) return;
    if (_guiaActiva !== clave) _render(clave);
    ov.classList.remove('hidden');
    // El scroll se resetea DESPUÉS de mostrar el modal: mientras el overlay
    // está en display:none el contenedor no tiene layout y el navegador
    // restaura la posición anterior. Siempre arrancamos desde el paso 1,
    // incluso al reabrir la misma guía.
    _irAlInicio();
  }

  /** Lleva el contenido al principio, sin animación y a prueba de layout. */
  function _irAlInicio() {
    var cont = _el('guiaContenido');
    if (!cont) return;
    var previo = cont.style.scrollBehavior;
    cont.style.scrollBehavior = 'auto';   // sin scroll suave al abrir
    cont.scrollTop = 0;
    requestAnimationFrame(function () {
      cont.scrollTop = 0;
      cont.style.scrollBehavior = previo || '';
      _marcarActivo();
    });
  }

  window.abrirGuiaIntegracion = abrirGuia;

  // ---------- Wiring ----------
  document.addEventListener('DOMContentLoaded', function () {
    var ov = _el('guiaOverlay');
    if (!ov) return;

    // Botones "Ver guía" repartidos en los modales de integración.
    document.querySelectorAll('[data-guia]').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        abrirGuia(btn.dataset.guia);
      });
    });

    // Navegación por el índice.
    _el('guiaIndice').addEventListener('click', function (e) {
      var it = e.target.closest('.guia-indice-item');
      if (!it) return;
      var sec = document.getElementById(it.dataset.target);
      if (sec) sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });

    // Links externos y botones de copiar dentro del contenido.
    _el('guiaContenidoInner').addEventListener('click', function (e) {
      var lnk = e.target.closest('.guia-link');
      if (lnk) {
        e.preventDefault();
        _abrirUrl(lnk.dataset.url);
        return;
      }
      var cp = e.target.closest('.guia-copy');
      if (cp) {
        e.preventDefault();
        _copiar(cp.dataset.copy || '', cp);
      }
    });

    // Resaltado del índice al hacer scroll.
    var raf = null;
    _el('guiaContenido').addEventListener('scroll', function () {
      if (raf) return;
      raf = requestAnimationFrame(function () { raf = null; _marcarActivo(); });
    });
  });
})();
