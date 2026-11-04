# Backup and restore

```bash
# PostgreSQL
docker compose exec postgres pg_dump -U flood -Fc flood_intel > backup/flood_intel.dump
docker compose exec -T postgres pg_restore -U flood -d flood_intel --clean < backup/flood_intel.dump

# MongoDB
docker compose exec mongodb mongodump -u flood -p "$MONGO_PASSWORD" --authenticationDatabase admin --archive > backup/mongo.archive
docker compose exec -T mongodb mongorestore -u flood -p "$MONGO_PASSWORD" --authenticationDatabase admin --archive --drop < backup/mongo.archive

# InfluxDB
docker compose exec influxdb influx backup /tmp/influx-backup -t "$INFLUX_TOKEN"
docker compose cp influxdb:/tmp/influx-backup backup/influx
docker compose cp backup/influx influxdb:/tmp/influx-restore
docker compose exec influxdb influx restore /tmp/influx-restore -t "$INFLUX_TOKEN" --full

# Neo4j (community edition: stop the database first)
docker compose stop neo4j
docker compose run --rm neo4j neo4j-admin database dump neo4j --to-path=/data/backup
```

**Results and audit artifacts:**
* Copy `results/` and `logs/` along with the database backups.
* Neo4j can always be rebuilt from PostgreSQL by running `python scripts/build_graph.py`, because PostgreSQL holds
  all derived evidence.
