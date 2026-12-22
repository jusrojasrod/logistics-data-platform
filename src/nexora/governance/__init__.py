"""Data governance and operations: catalog, lineage, quality, archive, backups and runs.

The modules of this package materialize the governance policy as tables of the
``meta`` schema, using the same ``etl_writer`` connection as the ingestion DAGs.
They also cover operations: PostgreSQL backups with their manifests and retention,
and the record of every DAG run in ``meta.pipeline_runs``.
"""
