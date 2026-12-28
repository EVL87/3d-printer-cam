<p align="center">
  <img src="assets/3d_printer_cam_logo.png" alt="3D Printer Cam Logo" width="340"/>
</p>

<h1 align="center">3D Printer Cam (Monitor Local + Timelapses) 🎥🖨️</h1>

<p align="center">
  <b>Monitor Web Local HTTPS y Timelapses en Segundo Plano para Impresoras 3D</b><br>
  Reutiliza cualquier teléfono Android compatible con LensCast junto a una Raspberry Pi o servidor Linux.
</p>

<p align="center">
  <a href="https://github.com/EVL87/3d-printer-cam/releases/tag/v0.1"><img src="https://img.shields.io/badge/Release-v0.1-10b981.svg" alt="Release v0.1"></a>
  <a href="https://github.com/EVL87/3d-printer-cam/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-0ea5e9.svg" alt="License MIT"></a>
  <img src="https://img.shields.io/badge/Red-Solo%20LAN-14b8a6.svg" alt="Solo LAN">
  <img src="https://img.shields.io/badge/C%C3%A1mara-Android%20%2B%20LensCast-22c55e.svg" alt="Android + LensCast">
</p>

---

**3D Printer Cam** es un monitor web ligero para **red local (LAN)** y grabador de timelapses para impresoras 3D, pensado para reutilizar **cualquier teléfono Android compatible con [LensCast](https://github.com/raulshma/lenscast/releases)** junto con un servidor Linux ligero (como una Raspberry Pi 3B+/4/5 o un mini PC).

> [!NOTE]
> Este proyecto está diseñado para **uso exclusivo en tu red local (LAN)**. Todo el video, las capturas y los timelapses permanecen dentro de tu red doméstica.

---

## ¿Qué problema resuelve?

Muchas impresoras 3D incluyen cámaras de baja calidad o generan timelapses que detienen el cabezal en cada capa, alargando la impresión. Con este proyecto:

- Reutilizas un teléfono Android con buena cámara (compatible con **LensCast**, Android 6.0+).
- Ves la impresión en vivo desde cualquier navegador de tu red local por **HTTPS**.
- Grabas **timelapses por intervalo en segundo plano** en el servidor, sin añadir tiempo extra a tus impresiones y sin depender de dejar abierta tu computadora o pestaña del navegador.
- Puedes montar el teléfono de forma independiente junto a la impresora (con un tripié flexible de escritorio o un soporte impreso en 3D), **sin añadir peso extra al eje Z**.

---

## Cómo funciona (arquitectura local)

```text
┌─────────────────────────────┐
│   Teléfono Android          │
│   con app LensCast          │
│   (MJPEG /stream, /snapshot)│
└──────────────┬──────────────┘
               │ Wi-Fi local (HTTP)
               ▼
┌─────────────────────────────┐
│   Servidor local Linux /    │
│   Raspberry Pi              │
│   Flask + FFmpeg (HTTPS)    │
│   • Proxy de video en vivo  │
│   • Timelapses en 2.º plano │
│   • Galería MP4 / JPG       │
│   • Login local + CSRF      │
└──────────────┬──────────────┘
               │ Red local LAN (HTTPS :8090)
               ▼
┌─────────────────────────────┐
│   Navegador (PC / móvil)    │
└─────────────────────────────┘
```

El servidor actúa como punto central dentro de la LAN: mientras la grabación de timelapse esté activa, el proceso corre en segundo plano en la Raspberry Pi o servidor Linux. Puedes cerrar la pestaña o apagar tu computadora y la captura continuará hasta que pulses **Detener y compilar MP4**.

---

## Características principales

- **Vista en vivo MJPEG** con controles de rotación (`0° / 90° / 180° / 270°`), espejo horizontal/vertical, reconexión y pantalla completa.
- **Capturas instantáneas (`.jpg`)** guardadas directamente en el servidor.
- **Timelapses en segundo plano (`.mp4`)** con intervalo configurable (1 a 3600 s) y FPS (`15`, `24`, `30`), compilados con `ffmpeg` (`libx264`, baja prioridad de CPU mediante `nice -n 19` y máximo 2 hilos para no saturar una Raspberry Pi).
- **Galería web integrada** para reproducir, descargar o eliminar videos y capturas.
- **Indicadores de salud del servidor**: temperatura de CPU, RAM libre, espacio disponible en disco y latencia de la cámara.
- **Seguridad para red local**:
  - HTTPS con certificado autofirmado (TLS 1.2+).
  - Portal de inicio de sesión con contraseña cifrada (`pbkdf2:sha256` en `server/data/auth.json`, permisos `0600`).
  - Protección CSRF en login/logout, límite de intentos fallidos y sanitización de nombres de archivo.
  - Unidad `systemd` de ejemplo con directivas de endurecimiento (`NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`).
- **Compatible con múltiples apps de cámara**: presets incluidos para **LensCast**, **IP Webcam** y rutas personalizadas.

---

## Requisitos

- **Teléfono Android** compatible con [LensCast](https://github.com/raulshma/lenscast/releases) (Android 6.0 / API 23 o superior).
- **Servidor en la misma red local**: Raspberry Pi (probado en Raspberry Pi 3B+ con 1 GB RAM, también compatible con Pi 4/5) o cualquier equipo Linux (Debian/Ubuntu).
- **Dependencias del servidor**: Python 3.9+, `Flask`, `requests`, `Werkzeug`, `ffmpeg` y `openssl`.
- **Soporte para el teléfono**: un tripié flexible de escritorio para celular o un soporte impreso en 3D.

---

## Instalación paso a paso

### 1. Preparar el teléfono Android

1. Descarga e instala la última versión de **LensCast** desde su página oficial de lanzamientos:
   https://github.com/raulshma/lenscast/releases
2. Conecta el teléfono a la misma red Wi-Fi local que tu servidor.
3. Abre **LensCast** e inicia el servidor de cámara. Toma nota de la dirección IP y puerto que muestra (por defecto puerto `8080`, rutas `/stream` y `/snapshot`).
4. **Recomendaciones para uso continuo**:
   - Asigna una **IP fija mediante reserva DHCP** en tu router local para que la dirección del teléfono no cambie al reiniciar.
   - Desactiva la optimización de batería para LensCast y mantén el teléfono conectado a un cargador.
   - Baja el brillo de pantalla al mínimo si deseas reducir temperatura y consumo.

### 2. Instalar el portal web en Raspberry Pi / Linux

Clona este repositorio y ejecuta el instalador interactivo:

```bash
git clone https://github.com/EVL87/3d-printer-cam.git
cd 3d-printer-cam
chmod +x install.sh
./install.sh
```

El script realiza automáticamente los siguientes pasos:
1. Instala `python3`, `python3-flask`, `python3-requests`, `ffmpeg` y `openssl` (en sistemas basados en Debian/Ubuntu/Raspberry Pi OS).
2. Genera un certificado HTTPS autofirmado en `server/data/certs/` con la IP local del servidor.
3. Te pide definir el usuario y contraseña de acceso al portal (se almacenan con hash en `server/data/auth.json`).
4. Opcionalmente instala y habilita el servicio `systemd` `printer-cam.service` para que arranque solo al encender el equipo.

#### Instalación manual (opcional)

```bash
sudo apt-get update && sudo apt-get install -y python3 python3-flask python3-requests ffmpeg openssl
# O con pip dentro de un entorno virtual:
# pip install -r server/requirements.txt

cd server
mkdir -p data/certs
openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout data/certs/key.pem -out data/certs/cert.pem -days 825 \
  -subj "/CN=3d-printer-cam.local"
chmod 600 data/certs/key.pem

python3 app.py --set-credentials
python3 app.py
```

### 3. Primer acceso

1. Desde cualquier navegador en tu red local, abre:
   `https://<IP-del-servidor>:8090`
2. Acepta el aviso de certificado autofirmado (esperado en HTTPS local).
3. Inicia sesión con el usuario y contraseña que configuraste.
4. En el panel **Conexión de cámara**, introduce la URL del teléfono (ejemplo: `http://192.168.1.100:8080`), elige el preset **LensCast**, pulsa **Probar conexión** y luego **Guardar**.

### Variables de entorno opcionales

| Variable | Por defecto | Descripción |
|---|---|---|
| `PRINTER_CAM_HOST` | `0.0.0.0` | Interfaz de red donde escucha el servidor |
| `PRINTER_CAM_PORT` | `8090` | Puerto HTTPS/HTTP del portal web |

Para cambiar tus credenciales en cualquier momento:

```bash
python3 server/app.py --set-credentials
```

---

## Soporte recomendado para el teléfono

Este repositorio se centra únicamente en el portal web y el servicio de grabación. Para sostener el teléfono frente a la impresora, tienes dos opciones prácticas y económicas:

### Opción 1: Tripié flexible de escritorio para celular (recomendado)
Un **mini tripié flexible para celular** (estilo *GorillaPod* o tripié de patas articuladas con pinza universal de resorte) suele ser la alternativa más rápida, compacta y versátil:
- Permite variar fácilmente la **altura, distancia y ángulo** según la pieza que estés imprimiendo.
- Su pinza con resorte viene diseñada para sujetar cualquier tamaño de teléfono sin piezas voluminosas.
- Ocupa muy poco espacio en la mesa y no añade peso ni vibraciones a la estructura de la impresora.

### Opción 2: Imprimir un soporte de la comunidad en 3D
Si prefieres imprimir el soporte tú mismo, existen cientos de modelos compactos y específicos para cada impresora 3D y tamaño de teléfono en:
- **[MakerWorld](https://makerworld.com/)** — busca por ejemplo `phone mount` o `camera mount` junto al modelo de tu impresora.
- **[Printables](https://www.printables.com/)** — gran variedad de bases de escritorio, abrazaderas de mesa y soportes articulados para smartphone.

> [!TIP]
> **Consejos de colocación:** coloca el teléfono sobre la mesa (independiente del eje Z) para no cargar peso adicional al motor ni transmitir vibraciones, y deja un poco de holgura en el cable USB de alimentación para que no jale el soporte.

---

## Estructura del repositorio

```text
3d-printer-cam/
├── assets/
│   └── 3d_printer_cam_logo.png
├── server/
│   ├── app.py
│   ├── printer-cam.service.example
│   ├── requirements.txt
│   ├── static/
│   │   ├── app.js
│   │   └── style.css
│   └── templates/
│       ├── index.html
│       └── login.html
├── install.sh
├── LICENSE
└── README.md
```

---

## Versión 0.1 y mejoras futuras

Esta es la **versión inicial (`v0.1`)**, funcional para monitoreo local, capturas y timelapses en segundo plano. Se irá iterando y mejorando en futuras versiones.

## Licencia

Distribuido bajo licencia [MIT](LICENSE).
