# Row limit measurement - 2027-01-01

`MAX_UPLOAD_ROWS`, the most rows one study may have, is 2,000 by default. This
report shows where that number comes from and when another one is better.

## What bounds a run

A run must finish within `JOB_HARD_TIMEOUT_SEC` (900 seconds). Sixty seconds
before that it gives up and its study is marked failed.

The time goes into looking up values in the ontologies, once for each different
value of a column. It therefore depends on how many different values a table has
and on which ontologies they belong to, not on the rows as such. The limit is set
in rows because they can be counted before a run starts.

Memory was not the constraint. The worker used at most 3.2 GiB, and at least
2.7 GiB of the 8 GB stayed available.

## Method

- **Host:** GitHub-hosted virtual machines cut down to the minimum in `DEPLOY.md`
  section 1. All containers shared two virtual CPUs, and 8 GB of memory was left,
  without swap.
- **Load:** two accounts submitted the same table at the same moment, because one
  worker runs two jobs at once (`WORKER_MAX_JOBS=2`). The cache of machine
  proposals was emptied before each size. The time limit was raised for the
  measurement, so that slow runs could finish.
- **Versions:** application `03778cc`, MetaHarmonizer `9cc0901`, knowledge base
  `dbdc9a27`.
- **Tables:** all built from public data.
  - *curatedMetagenomicData*: `metadata_samples/curated_meta.csv`, 21,881 rows and
    37 columns, in random order.
  - *GDC*: all 50,571 open-access cases of the NCI Genomic Data Commons, 36
    columns, in random order.
  - *Free text*: GDC cases whose diagnosis, body site and treatment were changed
    to differ in every row. This table is artificial and shows the worst case.

## Results

Each number is the slower of the two runs, in seconds.

curatedMetagenomicData, with its own target schema:

| Rows | Intel Xeon 6975P-C | AMD EPYC 9V45 | AMD EPYC 9V74 | AMD EPYC 7763 |
|---:|---:|---:|---:|---:|
| 1,000 | 100 | 241 | 301 | 335 |
| **2,000** | **135** | **336** | **418** | **475** |
| 3,000 | 170 | 428 | 545 | 604 |
| 4,000 | 191 | 475 | 618 | 699 |
| 5,000 | 223 | 562 | 704 | 784 |

All 21,881 rows took 1,098 seconds on an Intel Xeon 6973P-C, which is more than a
run may take. With the default target schema, 2,000 rows took 338 seconds on an
Intel Xeon 8370C and 370 on an AMD EPYC 9V45.

GDC, with the default target schema:

| Rows | Intel Xeon 6975P-C | Intel Xeon 8573C | AMD EPYC 9V74 |
|---:|---:|---:|---:|
| 5,000 | 73 | 155 | 203 |
| 10,000 | 87 | 185 | 244 |
| 25,000 | 104 | 218 | 291 |
| 50,571 | 121 | 248 | 334 |

Free text, with the default target schema:

| Rows | Intel Xeon 6975P-C | AMD EPYC 9V45 | AMD EPYC 9V74 |
|---:|---:|---:|---:|
| 500 | 120 | not run | not run |
| 1,000 | not run | 517 | 654 |
| 2,000 | 435 | 1,019 | 1,265 |

On the Intel Xeon 6975P-C the two virtual CPUs were two processor cores. On every
other machine they were the two threads of one core, as on many cloud hosts. That
matters: 5,000 rows of curatedMetagenomicData took 223 seconds on the 6975P-C and
404 on the closely related 6973P-C.

## Why 2,000

The aim was the largest limit at which the slowest real table needs about half of
the 900 seconds while a second run shares the host. The other half is for harder
tables and slower hosts. At 2,000 rows that table took 475 seconds (53%) on the
slowest processor and at most 418 (46%) on the others. At 3,000 rows it took up to
604 (67%).

## When to change it

- **Raise it** if your values repeat a lot, as in registry exports: all 50,571 GDC
  cases finished within six minutes. Raise it also if your host is faster.
- **Keep or lower it** if many columns hold free text. On the AMD processors,
  2,000 rows of it took longer than a run may. If your runs stop at the time
  limit, raise `JOB_HARD_TIMEOUT_SEC` or lower the row limit.

To find your own number, raise the limit, submit your largest table from two
accounts at the same moment, and read how long each run took:

```bash
docker compose logs worker | grep harmonize_job
```

The limit is `MAX_UPLOAD_ROWS` in `.env`. Apply a change with `docker compose up -d`.
