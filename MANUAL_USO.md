# Manual de uso (conciso) — Monitor SNMP Web

## Ver el estado

- Dashboard: `http://<host>:8080/` (o tu dominio si lo publicas con Nginx/Apache)
- API: `http://<host>:8080/api/devices`

## Agregar / quitar dispositivos

- **Agregar**: crea un YAML en `configs/devices/` y reinicia:

```bash
sudo systemctl restart monitor.service
```

- **Quitar**: borra el YAML y reinicia el servicio.

## Logs

```bash
sudo journalctl -u monitor.service -f
```

## Datos

- Base SQLite: `data/monitor.db`

