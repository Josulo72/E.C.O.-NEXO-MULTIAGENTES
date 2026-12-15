# E.C.O.-NEXO

![E.C.O.-NEXO pasa del encargo al plan, la revisión y la entrega](docs/encargo.gif)

*15 segundos de una prueba real del programa con agentes simulados. El encargo y la carpeta son de ejemplo.*

Yo quería abrir una web, elegir una carpeta de mi PC y decirle al equipo «este programa ya está empezado, continúa desde aquí». Y si al tocar una cosa rompía otra, quería que el equipo volviese atrás, la arreglase y comprobase otra vez el resultado. Para mí, eso es trabajar de principio a fin.

E.C.O.-NEXO es mi consola multiagente. La tele grande es el orquestador. Las otras tres son los trabajadores. Y la radio de la derecha es donde yo escribo el encargo y veo qué está pasando. Este es el programa que te llevas al descargarlo.

**[Descargar el ZIP](https://github.com/Josulo72/E.C.O.-NEXO-MULTIAGENTES/releases/download/v3.0.2/E.C.O.-NEXO-v3.0.2.zip)** · **[Ir directamente a la instalación](#cómo-arrancarlo)**

## Dónde la cagamos y cómo lo fuimos arreglando

**Me despisté con las dos versiones.** Quería que cualquiera pudiera descargarse E.C.O.-NEXO gratis y guardar algunas funciones extra para una versión privada. Cuando me puse a comparar las dos, me di cuenta de que había incluido en la gratuita más de lo que tenía pensado. En la práctica, las dos hacían casi lo mismo.

¿Y ahora qué? He dejado esas mejoras en la versión gratuita. Puedes usarla en tu PC con tu propia configuración. Si eliges un servicio de IA de pago, el uso de ese servicio corre por tu cuenta. Todavía estoy decidiendo qué funciones añadiré solo a la privada.

Al revisarlas también vi que me había quedado corto con los límites. Si tenías 17 archivos para un encargo, el último se quedaba fuera. Ahora el programa tiene en cuenta la memoria y el espacio libre de tu equipo. Lo probé desde el navegador con 18 adjuntos y llegaron los 18 intactos.

Con estos cambios pasaron las 97 pruebas de Windows de la versión gratuita. La prueba del navegador se quedó sin tiempo mientras se ejecutaban otras pruebas y pasó al repetirla por separado. Usé respuestas simuladas. Queda comprobar los cambios en Linux y con proveedores reales.

**La carpeta existía. La estaba mirando el ordenador equivocado.** Yo pegaba una ruta de mi disco y la web me decía «La carpeta de trabajo no existe». Claro que existía, la tenía delante. Lo que pasaba era que el servidor la estaba buscando en *su* disco. Y a mí de poco me servía tener que subir allí el proyecto o instalar Docker para elegir una carpeta. Lo resolvimos con un pequeño programa que se abre en mi ordenador. Pulso el dial de la radio, sale el selector de carpetas de mi sistema y el equipo trabaja en la que yo elijo. Da igual cómo se llame o dónde la tenga.

**En la V2 el orquestador hacía su trabajo. Al pasar a la V3 tocamos algo que ya funcionaba.** Yo elegía «Automática» para que el orquestador decidiera qué función hacía falta y siguiera con el encargo. Si después me tocaba a mí repartir los puestos, ¿para qué quería un orquestador? Lo corregimos. Ahora lee los documentos del encargo, asigna el trabajo que hace falta y mantiene la revisión independiente. Si el revisor devuelve una entrega, el equipo recibe el motivo y puede corregirla sin que yo tenga que hacer de mensajero.

**Había que decidir quién podía encender un trabajador apagado.** Imagina que dejo dos apagados y a mitad del encargo hace falta un segundo trabajador. Me parece bien que el orquestador pueda llamarlo. Ahora bien, la cuenta de pago la manejo yo. Por eso puede activar una reserva con suscripción o probar otro modelo gratuito de OpenRouter si el primero falla. DeepSeek y las demás API de pago las enciendo yo.

**También la cagamos con algo tan pequeño como un botón.** Habíamos hecho una radio antigua y el botón de elegir carpeta parecía pegado a última hora. Le di unas cuantas vueltas hasta caer en algo bastante sencillo: ¿qué hace el dial de una radio? Elige una emisora. Pues aquí elige una carpeta. Lo pusimos abajo, al lado de **Iniciar encargo**, con su aguja roja y el nombre de la carpeta en letras de puntos. Hace exactamente el mismo trabajo, pero ahora sabes dónde tocar y parece parte del aparato. Para mí eso también cuenta.

## Cómo sé que el equipo vuelve atrás

Hay una prueba pequeña que explica mejor lo que yo pedía que cualquier lista de funciones. Una función tiene que devolver `2`. El trabajador entrega una versión que devuelve `1`. El revisor la devuelve, el trabajador la corrige, se repiten las comprobaciones y el archivo termina devolviendo `2`. Entre una entrega y la siguiente nadie tiene que pulsar «continúa».

Desde la carpeta del programa puedes probar primero la recuperación de un trabajador con Python y sin claves. La prueba simula el fallo, activa la reserva, devuelve una entrega para corregirla y comprueba los archivos finales en una carpeta temporal.

```bash
python -m unittest test_team_offline.Tests.test_failed_writer_replaced_before_review
```

Para repetir también el ejemplo del valor `1` que pasa a `2`, necesitas Node.js con npm y `pytest` en el mismo Python que ejecuta la prueba. Los proveedores están simulados y las comprobaciones Python y npm se ejecutan sobre el proyecto de ejemplo. Ninguna de las dos pruebas gasta cuota.

```bash
python -m unittest test_team_e2e.EndToEnd.test_automatic_roles_finish_without_approval
```

En macOS o Linux usa `python3`.

## Cómo arrancarlo

Descarga el ZIP de arriba y **descomprímelo entero**. Elige la fila de tu equipo. Para abrir el panel no necesitas Docker.

| Equipo | Qué tienes que hacer |
| --- | --- |
| **Windows 10 u 11** | Si te falta Python, instala [Python 3.12 con Tcl/Tk](https://www.python.org/downloads/windows/). Después, doble clic en `Abrir E.C.O.-NEXO.cmd`. |
| **macOS** | Si te falta Python, instala [Python 3.12](https://www.python.org/downloads/macos/). Abre una terminal en la carpeta descomprimida y ejecuta `sh abrir.sh`. |
| **Linux con escritorio** | Necesitas Python 3.10 o posterior, Tk y venv. En Ubuntu o Debian puedes instalarlos con `sudo apt install python3 python3-tk python3-venv`. Desde la carpeta descomprimida ejecuta `sh abrir.sh`. |

Se abre el navegador. Deja abierta la terminal mientras trabajas. En macOS y Linux, la primera vez puede tardar un poco más mientras instala la biblioteca que protege tus claves.

### Qué probaría yo la primera vez

1. Entra en **Equipo → Claves API y conexiones**, introduce tu clave y pulsa **Guardar claves**. Cuando aparezca **Guardada**, elige el proveedor del equipo y pulsa **Guardar equipo**. Si usas OpenRouter, puedes empezar con tu clave y `openrouter/free`. Si ya usas Codex o Claude Code en ese ordenador, puedes aprovechar tu sesión. La descarga no lleva mis claves ni mis encargos.
2. Deja disponible el orquestador y un trabajador. Para un encargo con cambios, deja también un puesto disponible para revisar. Pulsa el dial y elige una carpeta pequeña que conozcas bien.
3. Pídele algo que puedas comprobar tú mismo. Por ejemplo: «Lee este proyecto y explícame por dónde empieza el programa». Si tienes unas instrucciones en `.md` o `.txt`, engánchalas con el clip y pulsa **Iniciar encargo**. En **Plan** verás el reparto. En **Ejecución**, qué hizo el equipo.

Dos detalles para ahorrarte tiempo. Si todas las teles siguen sin proveedor, revisa la conexión en **Equipo**. Y si el encargo exige ejecutar las suites automáticas en aislamiento, esa parte necesita un ejecutor Linux compatible. Puedes abrir el panel y trabajar con archivos en Windows y macOS.

La carpeta y el historial se quedan en tu equipo. Cuando un agente necesita leer un documento o un trozo de código, ese contenido se envía al proveedor que tú hayas elegido. Tenlo presente al elegir la carpeta.

## Licencia

He dejado el código propio de esta edición bajo [licencia MIT](LICENSE). Puedes descargarlo, usarlo y modificarlo conservando el aviso de autoría. GSAP, la biblioteca que mueve las animaciones, conserva su [licencia original](https://gsap.com/standard-license/). Los nombres y logotipos de los proveedores pertenecen a sus titulares.

## Límites de trabajo

El panel obtiene del motor los límites de entrada al conectarse. El motor vuelve a comprobar los recursos al recibir la solicitud. Para personalizar estos valores, define las variables de entorno en el proceso que inicia E.C.O.-NEXO. Se leen en el motor que ejecuta el encargo. No guardes claves en ellas.

| Variable | Predeterminado | Alcance |
|---|---:|---|
| `ECONEXO2_PLAN_JOBS` | 100 | Tareas por plan o ampliación |
| `ECONEXO2_JOB_PATHS` | 192 | Rutas autorizadas por tarea, incluidas las carpetas nuevas |
| `ECONEXO2_JOB_DEPS` | 100 | Dependencias directas de cada tarea |
| `ECONEXO2_BRIEF_CHARS` | 60 000 | Caracteres por encargo o ampliación |
| `ECONEXO2_ATTACHMENTS` | 128 | Documentos por encargo |
| `ECONEXO2_ATTACHMENTS_MIB` | 64 | MiB en total para adjuntos |
| `ECONEXO2_CHECK_MIB` | 256 | MiB para copiar el proyecto al entorno de pruebas |
| `ECONEXO2_CHECK_SECONDS` | 90 | Tiempo de la prueba con Bubblewrap |
| `ECONEXO2_TURN_SECONDS` | 240 | Segundos por turno de un agente |
| `ECONEXO2_API_SECONDS` | 180 | Tiempo de espera de la petición HTTP, limitado también por el turno |
| `ECONEXO2_OUTPUT_TOKENS` | 16 384 | Techo de salida para API, sujeto al modelo |
| `ECONEXO2_HISTORY_BYTES` | 524 288 | Techo del historial reciente por turno en UTF-8 cuando se conoce el contexto |

El tamaño real puede ser menor. Por cada 128 MiB disponibles de memoria, hasta 16 bloques y con un mínimo de un bloque, el plan admite 10 tareas, 12 rutas por tarea y 10 dependencias por tarea, sin exceder la configuración. Las rutas siguen siendo relativas, con permisos explícitos y revisión independiente. El equipo conserva sus cuatro puestos.

El motor reserva para adjuntos como máximo 1/32 de la memoria disponible y 1/8 del disco libre. El máximo de archivos se ajusta a razón de uno por cada 128 KiB de ese presupuesto. Se mantienen los formatos de la interfaz, Markdown y texto UTF-8. Las pruebas aisladas requieren Linux. La copia del proyecto se limita a una cuarta parte de la memoria y del disco temporales disponibles, con un máximo de 128 MiB en QEMU o 512 MiB en Bubblewrap. QEMU conserva su propio plazo de 240 segundos.

### Contexto y salida del modelo

Si el catálogo consultado desde el panel informa de la capacidad de un modelo de OpenRouter, el motor aprovecha esos datos. Puedes definir otros perfiles con `ECONEXO2_MODEL_LIMITS`, en JSON. Este ejemplo usa un identificador ficticio.

```json
{"openrouter:organizacion/modelo":{"context":65536,"output":8192}}
```

Usa el identificador real del proveedor y del modelo. También se admite un perfil general por proveedor, por ejemplo `codex`. Si hay datos del catálogo, el ajuste local solo puede reducirlos. En Codex y Claude Code los perfiles ajustan el historial que recibe cada CLI. El propio CLI controla la salida.

La estimación reserva espacio para la respuesta y utiliza los bytes UTF-8 como aproximación conservadora. No cuenta tokens exactos. El historial completo permanece en el diario. Las entregas que no quepan en el primer turno quedan pendientes de lectura. Sin datos del modelo ni ajustes específicos se mantienen 115 000 bytes de historial y las salidas API de 4096 tokens o 8192 en los modelos predeterminados. Estos topes son por llamada, no un presupuesto total del encargo.
