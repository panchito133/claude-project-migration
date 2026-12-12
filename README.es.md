# claude-project-migration

[English](README.md)

Un skill para Claude Code (y Kiro) que lleva un proyecto a otro PC **sin pisar nada de lo que ya haya allí**.
Empaqueta código, historial git, bases SQLite y las notas de memoria de Claude en un zip verificado, y lo instala en
la otra máquina fusionando con lo que exista.

Python 3.10+, solo biblioteca estándar. Sin dependencias.

## Qué hace

**Empaquetar (PC de origen)** crea `<proyecto>-migration-<fecha>.zip` con:
- el código y el historial `.git`,
- las bases SQLite (copia consistente con la API de backup de SQLite),
- las notas de memoria de Claude Code del proyecto,
- `manifest.json` (hashes de archivos, filas por tabla), un `README-MIGRATION.md` y una copia del propio script.

Nunca incluye cookies, sesiones, `.env`, claves, logs, `__pycache__`, `node_modules`, entornos virtuales ni
respaldos viejos (se guardan los 2 más recientes). Se niega a empaquetar si hay procesos del proyecto en marcha.

**Instalar (PC de destino)** nunca reemplaza. Si el destino ya existe, fusiona:
- **git:** crea una etiqueta `pre-migration-<fecha>` para poder volver, trae el historial del paquete y fusiona; si
  hay conflicto aborta sin tocar nada.
- **archivos distintos:** van a `_migration/<fecha>/`; nada se pisa.
- **SQLite:** la base existente se conserva; la del paquete se guarda como `*.migrated.db` y se comparan las filas
  por tabla, para que decidas cuál está más completa.
- **Memoria de Claude:** copia lo que falta, las notas distintas van a `*.migrated.md`; `MEMORY.md` solo gana líneas.

Se detiene al primer error y no instala dependencias salvo que pases `--install-deps`. El comando de
comprobación del paquete (`verify`, abajo) aparece en el plan y solo se ejecuta con `--run-verify`, así que un zip
ajeno no puede ejecutar nada en tu PC.

Todo **simula por defecto**; no se escribe nada hasta añadir `--apply`.

## Instalar el skill

Copia esta carpeta a `~/.claude/skills/project-migration` (Claude Code) o a
`<proyecto>/.kiro/skills/project-migration` (Kiro), abre un chat nuevo y di *"empaqueta este proyecto para llevarlo a otro PC"*.

## Usarlo sin el skill

```
python scripts/migrate.py pack    "<proyecto>" [--out DIR] [--memory-cwd "<ruta>"] [--apply]
python scripts/migrate.py install "<paquete.zip>" --dest "<ruta>" [--memory-cwd "<ruta>"] [--apply] [--install-deps] [--run-verify]
```

Ejecuta cada uno primero sin `--apply` para ver el plan.

Claude Code calcula la carpeta de memoria por la ruta desde la que se abre. Si abres Claude en una carpeta padre y no
en el proyecto, usa `--memory-cwd "<padre>"`; esa memoria puede traer notas de otros proyectos, así que revisa la
lista antes de empaquetar.

`.migrate.json` opcional en el proyecto:

```json
{"exclude": ["*.tmp"], "keep_backups": 2, "verify": "python app.py doctor",
 "warn_processes": ["app.py"], "tools": ["ffmpeg", "yt-dlp"]}
```

## Después de migrar

Abre Claude Code en la misma carpeta (la memoria se busca por ruta) y no sigas trabajando en el PC viejo sin volver a
empaquetar. No lances los mismos procesos largos en los dos PCs a la vez (límites por cuenta/IP, bases que divergen).

## Relacionado

[KCC: Kiro Claude Compatibility](https://github.com/panchito133/kiro-claude-compatibility) hace que Kiro trabaje como
Claude Code y migra un proyecto de Claude Code a Kiro en el mismo PC. Este repositorio es el otro caso: el mismo
entorno de Claude en otro PC.

## Tests

`python -m unittest discover -s tests` ejecuta pruebas de principio a fin (empaquetar, instalar, fusionar, no pisar) en
carpetas temporales y con un HOME falso. Tardan unos 30 segundos.

## Apoyo

Si te ayudó y quieres darme las gracias, puedes suscribirte a mi canal de YouTube: [Panchorus](https://www.youtube.com/@Panchorus). Es totalmente opcional.

## Licencia

[MIT](LICENSE)
