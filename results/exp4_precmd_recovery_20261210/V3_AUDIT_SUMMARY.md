Source: teammate branch exp-1 (author Ayush-Agrwl-BMSCE), commit 6e0de1b; not retrained or re-run by this repository; model not activated.

```text
Prevalence train / validation / test: 0.339487 / 0.286256 / 0.030785
Model | PR-AUC | Recall 1% | 5% | 10% | Largest tie
V2 | 0.686037 | 0.237652 | 0.977238 | 0.994567 | 48254
V3 calibrated | 0.872461 | 0.28841 | 0.964087 | 0.969145 | 15307
V3 safe (no pw_len) | 0.590414 | 0.194565 | 0.906445 | 0.994563 | 48254
Holdout | Rows | Positives | Rate | Within PR-AUC | Global PR-AUC (both V2/V3 full/V3 safe)
Go | 58788 | 137 | 0.00233 | 0.007942/0.001842/0.013006 | 0.240037/0.045964/0.20269
libssh | 2609 | 1621 | 0.621311 | 0.612165/0.498708/0.620581 | 0.273052/0.251576/0.251483
Unknown | 2764 | 211 | 0.076339 | 0.780571/0.798752/0.787303 | 0.442235/0.879578/0.586614
Mean importance: s1_algo_sum=0.295281, s1_kex_count=0.243142, s2_pw_len=0.192944, s1_key_alg_count=0.074493, s1_cipher_count=0.067796
Prospective eligible: not in file
```

The archived-cohort PR-AUC and recall@10% are high, but the most important features are SSH client handshake counts and password length.
Holding out the Go client family collapses the model's global PR-AUC and its within-family PR-AUC is near the family base rate.
The model without password length loses PR-AUC and produces large tie groups.
The file does not report the number of eligible prospective snapshots; this is not a validated live result.
