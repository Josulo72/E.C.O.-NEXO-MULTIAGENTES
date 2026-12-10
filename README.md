# E.C.O.-NEXO

![E.C.O.-NEXO pasa del encargo al plan, la revisión y la entrega](docs/encargo.gif)

*15 segundos de una prueba real del programa con agentes simulados. El encargo y la carpeta son de ejemplo.*

Yo quería abrir una web, elegir una carpeta de mi PC y decirle al equipo «este programa ya está empezado, continúa desde aquí». Y si al tocar una cosa rompía otra, quería que el equipo volviese atrás, la arreglase y comprobase otra vez el resultado. Para mí, eso es trabajar de principio a fin.

E.C.O.-NEXO es mi consola multiagente. La tele grande es el orquestador. Las otras tres son los trabajadores. Y la radio de la derecha es donde yo escribo el encargo y veo qué está pasando. Este es el programa que te llevas al descargarlo.

**[Descargar el ZIP](https://github.com/Josulo72/E.C.O.-NEXO-MULTIAGENTES/releases/download/v3.0.2/E.C.O.-NEXO-v3.0.2.zip)** · **[Ir directamente a la instalación](#cómo-arrancarlo)**

## Dónde la cagamos y cómo lo fuimos arreglando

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
