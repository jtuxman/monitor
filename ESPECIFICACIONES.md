# Especificaciones del programa: Monitor SNMP Web para Cisco 9300

## 1. Descripción general

Servicio en Python que corre de forma permanente en segundo plano en Linux (como
servicio `systemd`) y cuyo propósito es **monitorear dispositivos de red**
(inicialmente switches **Cisco Catalyst 9300**) mediante **SNMPv2c**, checks de
red (**ping ICMP**, **HTTP** y **SSH/TCP**) y recepción de eventos en tiempo
real (**SNMP Traps** y **Syslog**).

Los resultados se persisten en una base de datos local (SQLite) y se exponen en
una **página web** con:

- Un **dashboard** con un “widget” (tarjeta) por cada dispositivo monitoreado.
- Un **detalle por dispositivo** (al hacer click en su widget) que muestra el
  estado actual, el historial de métricas, los eventos, el syslog recibido y
  los MAC flaps detectados.

La configuración es **por dispositivo**, mediante un archivo de texto (YAML)
independiente por cada equipo. Agregar un dispositivo nuevo al monitoreo se
reduce a crear su archivo de configuración.

---

## 2. Requisitos funcionales

### 2.1. Ejecución en segundo plano

- El programa debe ejecutarse como **servicio `systemd`** en Linux.
- Debe arrancar automáticamente con el sistema y **reiniciarse ante fallo**.
- Los logs de la aplicación se escriben a **journald** (consultables con
  `journalctl -u monitor.service`).
- No debe requerir ejecución como `root`: se usarán **capabilities** del
  proceso para las operaciones privilegiadas (ver sección 5).

### 2.2. Monitoreo SNMP (SNMPv2c)

Para cada dispositivo configurado, el servicio debe consultar por SNMP, en el
intervalo definido en su config, al menos las siguientes variables del Cisco
9300 (los OIDs se declaran en el YAML del dispositivo, lo que permite
agregar/quitar variables sin tocar código):

- **Identidad / estado general**:
  `SNMPv2-MIB::sysName`, `sysDescr`, `sysUpTime`.
- **Carga de CPU** (`CISCO-PROCESS-MIB`):
  `cpmCPUTotal5secRev`, `cpmCPUTotal1minRev`, `cpmCPUTotal5minRev`.
- **Memoria** (`CISCO-ENHANCED-MEMPOOL-MIB`):
  `cempMemPoolUsed`, `cempMemPoolFree`.
- **Temperatura / fans / fuentes de poder**:
  - `CISCO-ENTITY-SENSOR-MIB::entSensorValue` + `ENTITY-MIB::entPhysicalName`.
  - `CISCO-ENVMON-MIB` para estado de sensores/fuentes/ventiladores.
- **Interfaces / puertos**:
  - `IF-MIB::ifTable`: `ifDescr`, `ifAdminStatus`, `ifOperStatus`.
  - `IF-MIB::ifXTable`: `ifName`, `ifSpeed`, `ifHCInOctets`, `ifHCOutOctets`,
    contadores de errores y descartes.
- **PoE (opcional)**:
  `CISCO-POWER-ETHERNET-EXT-MIB` / `POWER-ETHERNET-MIB`.
- **Detección complementaria de MAC flap (polling)**:
  `BRIDGE-MIB` / `Q-BRIDGE-MIB` (`dot1qTpFdbPort`) para detectar cambios de
  puerto de una misma MAC entre dos sondeos consecutivos.

El cliente SNMP debe soportar **timeouts** y **reintentos** configurables, y
marcar el check SNMP como fallido ante error para que se refleje en el estado
global del dispositivo.

### 2.3. Checks de red

Para cada dispositivo, y según lo habilitado en su config, se ejecutan:

- **Ping ICMP** real (no fallback TCP).
  - Registra: alcanzable sí/no, **latencia** (ms), pérdida.
- **HTTP**:
  - GET a una URL configurable.
  - Verifica **código de estado esperado** (p.ej. 200) y mide latencia.
- **SSH**:
  - **Conexión TCP** al puerto 22 (o el configurado) con lectura opcional del
    **banner**. No se requieren credenciales.

Cada check normaliza su resultado como: `ok`, `latency_ms`, `detail`.

### 2.4. Recepción de eventos en tiempo real

El servicio debe levantar dos receptores para capturar eventos “push” del
switch, en especial el mensaje:

```
%SW_MATM-4-MACFLAP_NOTIF: Host <MAC> in vlan <N> is flapping between port <A> and port <B>
```

- **Receptor SNMP Trap** (UDP/162):
  - Recibe traps de cualquiera de los dispositivos configurados.
  - Procesa específicamente `CISCO-SYSLOG-MIB` para convertir traps de syslog
    en eventos asociados al dispositivo por IP origen.
- **Receptor Syslog** (UDP/514):
  - Recibe los logs crudos del switch (identificado por IP origen) y los
    persiste en `syslog`.
  - Aplica un **motor de reglas** (basado en regex) para tipificar eventos:
    - Regla inicial obligatoria: `%SW_MATM-4-MACFLAP_NOTIF` → evento
      `MAC_FLAP` con campos `mac`, `vlan`, `port_a`, `port_b`, y actualización
      de contador por MAC en ventana móvil, persistido en la tabla
      `macflaps`.
    - Reglas adicionales iniciales: `%LINEPROTO-5-UPDOWN`,
      `%LINK-3-UPDOWN`, `%SEC_LOGIN-*`.
    - Las reglas deben ser **extensibles por configuración** (nuevos regex y
      nuevos tipos de evento sin cambiar código).

### 2.5. Persistencia e historial

Se usará **SQLite** (archivo único, sin servidor). Tablas mínimas:

- `devices` (`id`, `name`, `ip`, `config_path`, `config_file_order`,
  `config_index_in_file`, `group_name`, `last_seen`, `status`).
- `metrics` (`id`, `device_id`, `key`, `value`, `ts`).
- `checks` (`id`, `device_id`, `type`, `ok`, `latency_ms`, `detail`, `ts`).
- `events` (`id`, `device_id`, `type`, `level`, `message`, `data_json`, `ts`).
- `syslog` (`id`, `device_id`, `facility`, `severity`, `message`, `raw`, `ts`).
- `macflaps` (`id`, `device_id`, `mac`, `vlan`, `port_a`, `port_b`, `ts`).
- `alerts_sent` (`id`, `ts`, `subject`, `recipients`, `event_ids_json`,
  `status`, `error`).

El esquema se crea/migra automáticamente al iniciar el servicio.

### 2.6. Interfaz web

- **Dashboard** (`/`):
  - Lista de dispositivos como **widgets (tarjetas)**.
  - Cada tarjeta muestra: nombre, IP, estado global (OK / WARN / DOWN),
    últimos valores de CPU y temperatura, edad del último polling y un
    **indicador de MAC flap reciente** (si hubo flaps en los últimos N
    minutos).
  - Click en la tarjeta → página de detalle del dispositivo.
  - **Orden de despliegue**: el orden en que aparecen las tarjetas en la
    página **debe respetar el orden de los archivos de configuración** en
    `configs/devices/`. Reglas concretas:
    - Los archivos se cargan en **orden alfabético ascendente por nombre
      de archivo** (p.ej. `01-core.yml`, `02-acceso.yml`, `aps.yml`).
      Esto permite forzar el orden anteponiendo prefijos numéricos al
      nombre del archivo.
    - Dentro de un **archivo individual** (un dispositivo = un archivo),
      el dispositivo toma la posición del archivo.
    - Dentro de un **archivo de grupo**, los dispositivos se muestran en
      el mismo orden en que aparecen bajo la clave `devices:` del YAML.
    - Los dispositivos del mismo archivo se muestran **agrupados visualmente**
      en el dashboard (una fila/sección por archivo), con el `group_name`
      (si aplica) o el nombre del archivo como encabezado de la sección.
    - Este orden es la **ordenación por defecto**; la UI puede ofrecer
      ordenaciones alternativas (por nombre, estado, etc.) como opción
      del usuario, pero al cargar se muestra siempre primero el orden de
      los archivos de configuración.
- **Detalle** (`/device/{id}`):
  - Estado actual por check (SNMP, ping, HTTP, SSH) con latencias y
    timestamp.
  - **Tabla de puertos** (admin/oper status, tráfico, errores).
  - **Historial** (últimas 24h / 7d) por métrica: CPU, memoria,
    temperatura, tráfico por interfaz.
  - Pestaña **Eventos**: cambios de estado y traps SNMP recibidos.
  - Pestaña **Syslog**: logs crudos recibidos del dispositivo.
  - Pestaña **MAC flaps**: tabla con MAC, VLAN, puertos, timestamps y
    conteo por MAC.
- **API JSON** mínima para alimentar la UI:
  - `GET /api/devices`
  - `GET /api/devices/{id}`
  - `GET /api/devices/{id}/metrics?key=...&since=...`
  - `GET /api/devices/{id}/events`
  - `GET /api/devices/{id}/syslog`
  - `GET /api/devices/{id}/macflaps`

### 2.7. Alertas por correo electrónico

El servicio debe enviar **alertas por correo electrónico** cuando detecte
condiciones anómalas en uno o varios dispositivos monitoreados. Requisitos:

- **Agrupación en un solo correo**: las alertas no se envían una por una. El
  servicio mantiene una **ventana de agrupación** (p.ej. 60 segundos
  configurables) y al cerrarse envía **un único correo** que resume
  **todos los eventos ocurridos en esa ventana**, incluso si son de
  distintos dispositivos.
- **Envío vía SMTP** con soporte para:
  - Servidor, puerto, usuario, contraseña.
  - STARTTLS o SSL.
  - Remitente (`from`) y lista de destinatarios (`to`, opcional `cc`).
- **Condiciones que disparan alerta** (mínimas):
  - **Dispositivo caído** (DOWN): ping, SNMP, HTTP o SSH fallan durante N
    intentos consecutivos (configurable).
  - **Recuperación** (UP): transición de DOWN a OK.
  - **Carga alta**: métricas que superan un **umbral**:
    - CPU (ej. `cpu_1m > 80%` por X muestras).
    - Memoria usada (`mem_used_pct > 85%`).
    - Temperatura (`temp > umbral_sensor`).
    - Errores / descartes de interfaz superando una tasa.
    - Utilización de interfaz (`util_pct > 90%`).
  - **Variable alterada**: cualquier métrica configurada con umbrales
    (`warn`, `critical`) que cruce el umbral en cualquier dirección.
  - **Estado de interfaz**: paso de `up` a `down` en puertos marcados como
    críticos.
  - **Eventos de syslog / trap tipificados** por el motor de reglas, en
    especial:
    - `MAC_FLAP` (mensaje `%SW_MATM-4-MACFLAP_NOTIF`), con umbral opcional
      (ej. enviar alerta si se repite N veces en Y minutos).
    - `LINK_DOWN` (`%LINEPROTO-5-UPDOWN`, `%LINK-3-UPDOWN`).
    - Eventos de seguridad (`%SEC_LOGIN-*`).
    - Cualquier regla marcada como `alert: true` en la configuración.
- **Anti-spam / deduplicación**:
  - Mientras una condición siga activa, **no se repite** la alerta hasta
    que pase un tiempo configurable (ej. `re_alert_after_minutes: 30`) o
    cambie el estado (recuperación).
  - Las recuperaciones (OK de nuevo) también se notifican, agrupadas.
- **Contenido del correo**:
  - Asunto con resumen (ej.
    `[monitor] 3 alertas: 2 CRIT, 1 WARN — sw9300-lab-01, sw9300-core-02`).
  - Cuerpo en texto plano + HTML, con una sección por dispositivo y, dentro
    de cada dispositivo, la lista de eventos (tipo, severidad, mensaje,
    valor, timestamp) y un enlace al detalle web del dispositivo.
- **Configuración**:
  - Un archivo global `configs/alerts.yml` define SMTP, destinatarios,
    ventana de agrupación, política de re-alerta y umbrales por defecto.
  - Cada dispositivo puede **sobreescribir umbrales** y destinatarios en su
    propio YAML (sección `alerts:`).

#### 2.7.1. Ejemplo de `configs/alerts.yml`

```yaml
smtp:
  host: smtp.ejemplo.com
  port: 587
  username: monitor@ejemplo.com
  password: "********"
  use_starttls: true
  from: "Monitor de red <monitor@ejemplo.com>"
  to:
    - noc@ejemplo.com
    - redes@ejemplo.com

grouping:
  window_seconds: 60
  max_events_per_email: 200

re_alert:
  after_minutes: 30
  notify_recovery: true

thresholds_defaults:
  cpu_1m:          { warn: 70,  critical: 85 }
  mem_used_pct:    { warn: 75,  critical: 90 }
  temperature_c:   { warn: 55,  critical: 70 }
  iface_util_pct:  { warn: 80,  critical: 95 }

event_rules_alert:
  MAC_FLAP:   { alert: true, repeat_window_min: 5, min_count: 2 }
  LINK_DOWN:  { alert: true }
  SEC_LOGIN:  { alert: true }
```

### 2.8. Gestión de dispositivos por archivo de configuración

Se soportan **dos modos** de configuración, que conviven en la misma carpeta
`configs/devices/`:

1. **Archivo por dispositivo** (un YAML por equipo) — ver sección 3.
2. **Archivo de grupo** (un YAML con varios equipos que comparten los mismos
   servicios a monitorear) — ver sección 3.2.

Reglas comunes:

- Agregar nuevos dispositivos al monitoreo = agregar archivos YAML (de
  cualquiera de los dos tipos) en `configs/devices/`.
- El servicio debe detectar archivos nuevos/modificados al iniciar (y, como
  mejora, en caliente mediante recarga).
- Ante errores de validación de un archivo, los dispositivos afectados se
  omiten y el error se registra, sin afectar al resto.
- El `name` de cada dispositivo debe ser **único** en todo el sistema (da
  igual de qué archivo provenga). Si un grupo no define `name` explícito
  por dispositivo, se genera a partir del prefijo del grupo + IP/host.
- **Orden de carga y despliegue**: los archivos se cargan en **orden
  alfabético ascendente** por nombre de archivo, y los dispositivos dentro
  de cada archivo en el orden en que aparecen en el YAML. Ese mismo orden
  se usa como orden por defecto en la UI (ver sección 2.6). Para forzar un
  orden explícito se recomienda anteponer prefijos numéricos al nombre de
  archivo (p.ej. `01-core.yml`, `02-distribucion.yml`, `03-acceso.yml`).

---

## 3. Formato del archivo de configuración por dispositivo

Archivo YAML en `configs/devices/<nombre>.yml`. Campos:

- Identidad:
  - `name` (obligatorio, único)
  - `site` (opcional)
  - `ip` (obligatorio)
  - `mac` (opcional)
- SNMP:
  - `version: v2c`
  - `community: <read-only>`
  - `port: 161`
  - `timeout_ms: 1500`
  - `retries: 2`
  - `oids:` lista de entradas `{ key, oid, type }`
    (CPU, temperatura, memoria, interfaces, etc.). Permite escoger perfil
    `cisco_9300` como set base ampliable.
- Checks:
  - `ping: { enabled: true, interval_s: 30, timeout_ms: 1000 }`
  - `http: { enabled: false, url: "...", expect_status: 200, interval_s: 60, timeout_s: 5 }`
  - `ssh:  { enabled: true, port: 22, interval_s: 60, timeout_s: 5 }`
- Recepción push:
  - `syslog: { enabled: true }`
  - `traps:  { enabled: true }`
- Scheduling:
  - `poll_interval_s: 30` (SNMP)
- Alertas (opcional, sobrescribe `configs/alerts.yml`):
  - `alerts:`
    - `extra_recipients: [ ... ]`
    - `thresholds:` (por métrica; mismas claves que
      `thresholds_defaults`)
    - `critical_interfaces: [GigabitEthernet1/0/1, ...]`

### 3.1. Ejemplo mínimo

```yaml
name: sw9300-lab-01
site: Lab
ip: 10.0.0.10
mac: "aa:bb:cc:dd:ee:ff"

snmp:
  version: v2c
  community: public
  port: 161
  timeout_ms: 1500
  retries: 2
  profile: cisco_9300
  oids:
    - { key: cpu_5m,   oid: 1.3.6.1.4.1.9.9.109.1.1.1.1.8.1,  type: gauge }
    - { key: mem_used, oid: 1.3.6.1.4.1.9.9.221.1.1.1.1.18.1, type: gauge }

checks:
  ping: { enabled: true,  interval_s: 30, timeout_ms: 1000 }
  http: { enabled: false, url: "", expect_status: 200, interval_s: 60, timeout_s: 5 }
  ssh:  { enabled: true,  port: 22, interval_s: 60, timeout_s: 5 }

receivers:
  syslog: { enabled: true }
  traps:  { enabled: true }

scheduling:
  poll_interval_s: 30

alerts:
  extra_recipients:
    - lab-admin@ejemplo.com
  thresholds:
    cpu_1m:        { warn: 75, critical: 90 }
    temperature_c: { warn: 60, critical: 75 }
  critical_interfaces:
    - GigabitEthernet1/0/1
    - GigabitEthernet1/0/2
```

### 3.2. Formato de archivo de grupo (varios dispositivos en uno)

Cuando se quieren monitorear **varios equipos similares con los mismos
servicios** (ej. todos los switches de acceso de un piso, todos los APs, o
un bloque de IPs), se permite declarar un **grupo** en un único archivo YAML
dentro de `configs/devices/`.

Un archivo de grupo debe identificarse con el campo superior `kind: group`.
La estructura es:

- `kind: group` (obligatorio para que se interprete como grupo).
- `group_name`: nombre lógico del grupo (p.ej. `switches-acceso-piso1`).
- `defaults:` plantilla compartida por todos los dispositivos del grupo.
  Contiene **exactamente las mismas secciones** que un dispositivo
  individual (identidad parcial, `snmp`, `checks`, `receivers`,
  `scheduling`, `alerts`).
- `devices:` lista de dispositivos del grupo. Cada entrada puede ser tan
  simple como una IP, o un objeto con overrides:
  - Forma corta: `- 10.0.1.11` (toma todo de `defaults`).
  - Forma extendida: `- { name: sw-acc-01, ip: 10.0.1.11, mac: "...", overrides: { ... } }`
    donde `overrides` permite sobrescribir cualquier sub-sección de
    `defaults` (por ejemplo cambiar `community`, intervalos o umbrales de
    un equipo puntual) usando **merge profundo** (deep merge).

Reglas:

- Los campos obligatorios (`ip` y `name`) se exigen a nivel de dispositivo.
  Si no se define `name` por dispositivo, se genera con
  `<group_name>-<ip o hostname>` (único en todo el sistema).
- Cada dispositivo del grupo se trata internamente como un dispositivo
  independiente (tiene su propia tarjeta en el dashboard, su propio
  historial, sus propios eventos y sus propias alertas).
- El grupo **no** tiene vista propia en el dashboard (para no duplicar
  información); es solo un mecanismo de **configuración**.
- Se pueden combinar varios archivos de grupo y archivos individuales
  libremente.

#### 3.2.1. Ejemplo: grupo de switches de acceso con IPs simples

```yaml
kind: group
group_name: switches-acceso-piso1
site: Piso 1

defaults:
  snmp:
    version: v2c
    community: public
    port: 161
    timeout_ms: 1500
    retries: 2
    profile: cisco_9300

  checks:
    ping: { enabled: true,  interval_s: 30, timeout_ms: 1000 }
    http: { enabled: false, url: "", expect_status: 200, interval_s: 60, timeout_s: 5 }
    ssh:  { enabled: true,  port: 22, interval_s: 60, timeout_s: 5 }

  receivers:
    syslog: { enabled: true }
    traps:  { enabled: true }

  scheduling:
    poll_interval_s: 30

  alerts:
    thresholds:
      cpu_1m:        { warn: 75, critical: 90 }
      temperature_c: { warn: 60, critical: 75 }

devices:
  - 10.0.1.11
  - 10.0.1.12
  - 10.0.1.13
  - 10.0.1.14
```

#### 3.2.2. Ejemplo: grupo con overrides por equipo

```yaml
kind: group
group_name: core-switches
site: DataCenter

defaults:
  snmp:
    version: v2c
    community: public
    profile: cisco_9300
  checks:
    ping: { enabled: true, interval_s: 15, timeout_ms: 800 }
    ssh:  { enabled: true, port: 22, interval_s: 60, timeout_s: 5 }
    http: { enabled: false }
  receivers:
    syslog: { enabled: true }
    traps:  { enabled: true }
  scheduling:
    poll_interval_s: 20
  alerts:
    thresholds:
      cpu_1m: { warn: 70, critical: 85 }

devices:
  - { name: core-sw-01, ip: 10.0.0.1, mac: "aa:bb:cc:00:00:01" }
  - { name: core-sw-02, ip: 10.0.0.2, mac: "aa:bb:cc:00:00:02" }
  - name: core-sw-03
    ip: 10.0.0.3
    mac: "aa:bb:cc:00:00:03"
    overrides:
      snmp:
        community: secreta-solo-este
      scheduling:
        poll_interval_s: 10
      alerts:
        thresholds:
          cpu_1m: { warn: 60, critical: 80 }
        critical_interfaces:
          - TenGigabitEthernet1/1/1
          - TenGigabitEthernet1/1/2
```

---

## 4. Arquitectura

Un solo proceso Python con varios subcomponentes en paralelo:

- **Scheduler + Poller SNMP + Checks** (pull) por dispositivo.
- **Trap Receiver** (push, UDP/162).
- **Syslog Receiver** (push, UDP/514) con **motor de reglas**.
- **Alert Manager**: evalúa umbrales y eventos, aplica agrupación /
  deduplicación y envía correos vía SMTP.
- **Web server** (dashboard + detalle + API JSON).
- **Store SQLite** compartido por todos los componentes.

### 4.1. Diagrama

```mermaid
flowchart TD
  systemd[systemdService] --> app[PythonApp]
  app --> scheduler[Scheduler]
  scheduler --> snmpPoll[SNMPPoller]
  scheduler --> netChecks[PingHttpSshChecks]
  app --> trapRx["TrapReceiver UDP 162"]
  app --> sysRx["SyslogReceiver UDP 514"]
  sysRx --> rules[RuleEngine]
  rules --> store[SQLiteStore]
  trapRx --> store
  snmpPoll --> store
  netChecks --> store
  snmpPoll --> alertMgr[AlertManager]
  netChecks --> alertMgr
  rules --> alertMgr
  trapRx --> alertMgr
  alertMgr --> smtp[SMTPServer]
  alertMgr --> store
  app --> web[WebServer]
  web --> store
  cisco[CiscoSwitch9300] -.-> snmpPoll
  cisco -.-> trapRx
  cisco -.-> sysRx
```

### 4.2. Estructura de proyecto propuesta

```
monitor/
  app/
    main.py                 # entrypoint: arranca scheduler, receivers y web
    poller/                 # scheduler y lógica de sondeo
    checks/                 # ping / http / ssh
    snmp/                   # cliente SNMP y collectors (perfil cisco_9300)
    receivers/              # trap receiver, syslog receiver, motor de reglas
    alerts/                 # alert manager (umbrales, agrupación, SMTP)
    store/                  # SQLite: schema, queries
    web/                    # rutas, templates, static
  configs/
    alerts.yml              # SMTP, destinatarios, agrupación, umbrales defecto
    devices/                # un YAML por dispositivo
  scripts/                  # instalación systemd, utilidades
  requirements.txt
  README.md
  ESPECIFICACIONES.md       # este documento
```

---

## 5. Requisitos no funcionales

### 5.1. Entorno

- SO: Linux (se asume distribución con `systemd`).
- Python: 3.10+.
- Base de datos: SQLite local (archivo en `./data/monitor.db`).

### 5.2. Seguridad y privilegios

- El servicio corre como **usuario no root**.
- Se otorgan **capabilities** al proceso:
  - `CAP_NET_RAW` → ping ICMP.
  - `CAP_NET_BIND_SERVICE` → escuchar `162/udp` (traps) y `514/udp` (syslog).
- `community` SNMPv2c se guarda en el YAML del dispositivo. Se recomienda:
  - Permisos **solo lectura** en el switch.
  - Restringir por **ACL** quién puede hacer SNMP al dispositivo.
  - Proteger los archivos `configs/devices/*.yml` con permisos de FS.
- Los puertos `162/udp` y `514/udp` deben exponerse únicamente a la red de
  gestión / dispositivos monitoreados.
- **Credenciales SMTP** en `configs/alerts.yml` se protegen con permisos de
  FS restrictivos (`chmod 600`) y propietario = usuario del servicio. Se
  recomienda usar una cuenta dedicada de envío.

### 5.3. Robustez

- Un fallo al sondear un dispositivo **no afecta** al resto.
- Un archivo de config inválido se reporta y se omite, pero el servicio sigue.
- El servicio sigue aceptando traps/syslog aunque un dispositivo esté caído.

### 5.4. Rendimiento inicial

- Objetivo: soportar cómodamente **hasta ~100 dispositivos** con intervalos
  de polling de 30–60s en un servidor modesto.
- Intervalos y timeouts son por dispositivo (ajustables en su YAML).

---

## 6. Configuración del switch Cisco 9300 (lado red)

Para que el monitoreo funcione completo, en el switch se debe configurar (valores de referencia):

```
snmp-server community <community> RO
snmp-server enable traps syslog
snmp-server host <IP_MONITOR> version 2c <community> syslog

logging host <IP_MONITOR>
logging trap informational
```

Opcional recomendado:

- ACL que restrinja quién puede consultar SNMP al switch.
- Asegurar que el mensaje `%SW_MATM-4-MACFLAP_NOTIF` esté dentro del nivel
  configurado en `logging trap` (nivel 4 / warning o superior lo cubre).

---

## 7. Entregables

- Código fuente del servicio (estructura descrita en 4.2).
- `requirements.txt` con dependencias fijadas.
- Unidad `systemd` (`monitor.service`) y script de instalación.
- Plantilla de archivo de configuración por dispositivo.
- `README.md` con instrucciones de instalación, configuración del switch,
  arranque y operación.
- Esta especificación (`ESPECIFICACIONES.md`).

---

## 8. Alcance futuro (fuera de la primera versión)

- Soporte **SNMPv3** (usuario + auth + priv) manteniendo el mismo formato de
  config (`snmp.version: v3`).
- Autenticación básica / login en la web.
- Notificaciones adicionales por **webhook / chat** (Slack, Teams, Telegram)
  como complemento al correo.
- Gráficas avanzadas (heatmaps de puertos, top talkers).
- Backup / rotación de la base SQLite y retención configurable por tabla.
