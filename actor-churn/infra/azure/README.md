# Azure topology

This directory describes the topology. The runner's Azure command checks formatting and validates the configuration locally.

```sh
terraform -chdir=actor-churn/infra/azure init -backend=false -input=false
python3 actor-churn/bench.py --topology terraform-azure
```

The first command installs the locked provider locally without configuring a backend. The second runs `terraform fmt -check` and `terraform validate`.

| Tier | Subject nodes | Load generators |
|---:|---|---|
| 6 | 6 × Standard_D16as_v7 | 1 × Standard_D8as_v7 |
| 12 | 12 × Standard_D16as_v7 | 2 × Standard_D8as_v7 |
| 24 | 24 × Standard_D16as_v7 | 4 × Standard_D8as_v7 |

Each subject has one 1 TiB Premium SSD v2 data disk at LUN 0, with host caching disabled, 3,000 IOPS and 125 MB/s. The same zone, OS image version, machine shapes, data disk settings and actor levels apply to every platform in a matched tier. Each load generator takes a disjoint shard of the suite's plan. `../../schedule.json` is the source for actor counts and the write schedule. After a cloud hold is lifted, a coordinator needs to collect all shards on a shared epoch and analyze them as one receipt. This checkout validates the configuration only.

Azure Blob has its own native endpoint. The optional S3 endpoint identifies a private MinIO shared by all platforms in an S3 arm. Blob receipts and S3 receipts describe different durability arms. The configuration contains no credentials.
