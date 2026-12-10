# E.C.O.-NEXO

Quería poder decirle a un equipo de agentes «continúa este proyecto» y ver qué hacía cada uno. Me cansaba tener que copiar la respuesta de una conversación a otra y hacer yo de mensajero cada vez que algo salía mal. Por eso hice E.C.O.-NEXO.

La mesa de la captura es el programa de verdad. La tele grande es el orquestador. Las otras tres son los trabajadores. En la radio escribes el encargo, adjuntas tus notas si las hay y eliges la carpeta con el dial.

![Panel de E.C.O.-NEXO con el orquestador, los trabajadores y la radio del encargo](docs/panel.png)

**[Descargar el programa en ZIP](https://github.com/Josulo72/E.C.O.-NEXO-MULTIAGENTES/archive/refs/heads/main.zip)** · **[Cómo arrancarlo](#cómo-arrancarlo)**

## Un ejemplo que puedes comprobar

En una de las pruebas, una función tiene que devolver `2`. La primera entrega devuelve `1`. El revisor detecta el fallo y devuelve el trabajo. El autor corrige la función, se repiten las comprobaciones y el orquestador aplica la versión que devuelve `2`. El archivo de la carpeta de prueba termina con ese cambio.

Me importaba ese último paso. Si tengo que decirle yo «eso está mal, vuelve a intentarlo» en cada vuelta, sigo haciendo yo de orquestador. Puedes reproducir el recorrido en una carpeta temporal con agentes simulados y sin gastar cuota:

```bash
python -m unittest test_team_e2e.EndToEnd.test_automatic_roles_finish_without_approval
```

En macOS y Linux usa `python3`. En este ejemplo también se simula el ejecutor de las suites del proyecto. Sirve para comprobar el circuito completo de devolución y entrega.

## Cómo arrancarlo

Descarga el ZIP y **descomprímelo entero** en una carpeta tuya. El panel se abre en tu navegador y trabaja en tu equipo. Estos lanzadores funcionan sin Docker.

| Tu equipo | Qué hacer |
| --- | --- |
| **Windows 10 u 11** | Instala [Python 3.12 con Tcl/Tk](https://www.python.org/downloads/windows/) si aún no lo tienes. Abre `Abrir E.C.O.-NEXO.cmd` con doble clic. |
| **macOS** | Instala [Python 3.12](https://www.python.org/downloads/macos/) si lo necesitas. Abre una terminal en la carpeta descomprimida y ejecuta `sh abrir.sh`. |
| **Linux con escritorio** | Necesitas Python 3.10 o posterior, Tk y venv. En Ubuntu o Debian puedes instalarlos con `sudo apt install python3 python3-tk python3-venv`. Desde la carpeta descomprimida ejecuta `sh abrir.sh`. |

En macOS y Linux el lanzador instala `cryptography` en un entorno de la propia carpeta si tu Python todavía no lo tiene. En Windows se usa la protección de credenciales de tu usuario. Deja abierta la terminal mientras trabajas. Para volver otro día, abre el mismo lanzador.

### Tu primer encargo

1. Abre **Equipo**. Para empezar con **OpenRouter**, introduce tu propia clave, elige el modelo `openrouter/free` y guarda. También puedes usar DeepSeek con tu clave, o Codex y Claude Code si ya tienes su herramienta instalada y has iniciado sesión en ese ordenador. Los modelos y el consumo dependen de tu cuenta.
2. Configura el orquestador y al menos un trabajador. Si pides cambios en archivos, deja disponible otro puesto para que pueda revisarlos. En **Automática**, el orquestador asigna las funciones según el encargo.
3. Pulsa **Elegir carpeta** en el dial. Para la primera prueba elige una carpeta pequeña con algún archivo de texto. Prueba con «Léeme este proyecto y explícame por dónde empezar». El clip admite documentos `.md` y `.txt`.
4. Pulsa **Iniciar encargo**. En **Plan** verás el reparto y en **Ejecución**, qué ha entregado cada puesto. Puedes abrir las terminales para leer el detalle.

### Cosas con las que me encontré

- **La carpeta que veía el servidor no era la de mi PC.** Quería elegir una carpeta cualquiera de mi disco. Por eso el lanzador abre el selector del sistema y la edición de escritorio escucha en la dirección local de tu propio ordenador.
- **Un trabajador apagado podía hacer falta a mitad del encargo.** El orquestador puede activar una reserva con suscripción o con OpenRouter gratuito. En esta última ruta se exige precio cero y, si un modelo falla, se prueban alternativas gratuitas. DeepSeek y las demás opciones de pago las activa la persona que maneja el equipo.
- **Que un agente diga «ya está» no basta.** Los cambios se preparan antes de aplicarlos. Si el original ha cambiado mientras el equipo trabajaba, el programa comprueba esa diferencia antes de escribir encima. Las suites automáticas aisladas del proyecto requieren un ejecutor Linux compatible. En Windows o macOS puedes planificar, revisar y trabajar con archivos. Un encargo que exija esas suites necesita ese ejecutor.
- **Una carpeta local puede contener información privada.** El historial se guarda en tu equipo. Los documentos y fragmentos que el agente necesita para el encargo se envían al proveedor que tú hayas elegido. La descarga viene sin cuentas, claves de proveedores ni encargos míos.

Si el panel abre pero los agentes aparecen sin conexión, entra en **Equipo** y comprueba el proveedor. Si has elegido un CLI, comprueba también que puedes abrirlo desde una terminal de ese ordenador.

## Licencia

El código propio de esta edición pública se distribuye bajo la [licencia MIT](LICENSE). La biblioteca de animación GSAP conserva su [licencia original](https://gsap.com/standard-license/). Los nombres y logotipos de los proveedores pertenecen a sus titulares.
