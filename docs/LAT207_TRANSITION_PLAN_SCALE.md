# LAT-207 : plan de transition à 774 Mo (défaut 2)

Mesures du 2026-12-05 sur un état entièrement synthétique, sans aucune copie d'un état installé.

## Environnement

WSL2, noyau Linux 6.18, 12 vCPU, disque SSD, CPython 3.11.18 et SQLite intégré, lancés par `uv run`. Un seul processus, au premier plan.

## Représentativité des durées

Toutes les durées de ce rapport ont été mesurées dans l'environnement des agents : WSL2, Ryzen 5 3600 à 12 vCPU, 16 Go, SSD local, hôte partagé avec d'autres agents. Elles **ne proviennent pas du service de production**, qui tourne sous Railway avec 1 vCPU et 2 Go. Le hachage est mono-fil, donc le nombre de cœurs pèse peu, mais un vCPU plus lent ou partagé et un disque réseau allongent les durées.

D'une machine à l'autre ou d'une charge à l'autre, l'écart est déjà net ici. `apply` compact prend 15,6 s sur un hôte peu chargé (premiers runs), 20,69 s dans la revue de Stella et jusqu'à 23,44 s sur 5 passages sous charge, soit +50 % pour le même code. La marge restante sous la borne de 30 s va donc de 14,4 s à **6,1 s** au maximum observé, qui est `prepare_plan` compact à 23,89 s. Un ralentissement de plus de 25 % par rapport à ce maximum ferait refuser l'opération par la borne. Le refus resterait propre (pas d'intention publiée), mais la transition n'aurait pas lieu.

Rien dans ce rapport ne vaut validation en production. La répétition sur une copie de l'état de production, dans le service Railway, est à faire par Thomas.

## État synthétique

Le générateur est `tests/release_transition_scale.py` (graine 207). Il refuse tout chemin hors de `.test-tmp*/`. La base est ajoutée au fixture natif `NativeTransitionFixture` sous `worker/adaptive_200/synthetic_history.sqlite`, par lien physique, et n'est lue qu'en mode immuable (tests de `prepare_plan`).

| Mesure | Valeur |
|---|---|
| Cible | 774 030 213 octets |
| Fichier SQLite | 774 619 136 octets (page_size 4096, page_count 189 116) |
| État total hors launch (worker + supervisor) | 776 762 268 octets |
| `synthetic_quotes` | 1 000 000 lignes : INTEGER, TEXT, INTEGER, REAL, REAL, INTEGER ; 55,3 Mo de charge utile |
| `synthetic_journal` | 1 000 000 lignes : JSON de 12 à 35 réels et texte de 40 à 159 caractères, distribution uniforme ; 469,8 Mo |
| `synthetic_snapshots` | 117 000 lignes : BLOB aléatoire de 400 à 2199 octets, REAL pour une ligne sur cinq et NULL pour quatre lignes sur cinq ; 153,9 Mo |
| Index | `synthetic_quotes_symbol(symbol, at_ms)` |

Le coût de hachage vient de vraies lignes de types mêlés, pas de pages de remplissage. Deux tables sont exactement au budget de 1 000 000 lignes.

## Avant le correctif (integration @ 0d9a2eb)

| Opération | Durée |
|---|---|
| `_database_hash` sur la base seule | 23,62 s |
| Un passage `_protected` sur tout l'état | 21,19 s |
| `prepare_plan` (deux passages `_protected`) | `TimeoutError` à 30,12 s |
| RSS pic | 752 Mo |

Profil d'un passage sur la base seule (environ 19 s) :

| Poste | Durée |
|---|---|
| `json.dumps` trié, recréé à chaque ligne | 9,0 s |
| Conversion des valeurs | 3,8 s |
| Lecture SQLite | 2,8 s |
| sha256 | 2,0 s |
| Tri | 1,3 s |

La mémoire venait du dictionnaire de toutes les empreintes de lignes, puis de sa sérialisation JSON complète avant le hachage final.

## Correctif (`scripts/paper_release_transition.py`)

1. **Même empreinte, calcul plus rapide.** Le script réutilise un seul `JSONEncoder` aux réglages identiques à `_json`. Il ne convertit les valeurs que si la ligne contient un BLOB. Le hachage final est calculé en flux, table par table dans l'ordre des noms : chaque liste triée est libérée aussitôt. Le résultat est **octet pour octet identique** à l'ancienne formule, ce que prouve `test_streamed_hash_is_byte_identical_to_recorded_formula`. Les audits déjà enregistrés sur le volume restent donc valides, de même que `paper_cloud_install.py`, qui compare des empreintes avant et après.
2. **Pas de deuxième calcul pour un fichier inchangé.** La plus externe des opérations `_bounded` ouvre un cache qui lui est propre. La clé est `(chemin, masque, st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)`, relevée avant et après le calcul : un fichier modifié pendant le calcul n'est pas mis en cache. Le second passage de `prepare_plan` (« source changed during plan inspection ») reste en place ; pour une base inchangée il se réduit à un `stat`. Toute écriture change `mtime` ou `ctime`, donc entraîne un nouveau calcul (`test_bounded_cache_rehashes_a_modified_file`). Les écritures du transfert lui-même (`_change`) invalident aussi l'entrée. Le cache est retiré à la sortie de l'opération.

La borne de 30 s, ses contrôles et les budgets ne changent pas.

Limite assumée : une écriture concurrente pendant un passage, de même taille et dans le même tic d'horloge du système de fichiers que l'écriture précédente, ne serait pas vue par le second passage. Les entrées sont des copies fermées sans fichiers annexes, lues en mode immuable ; un tel écrivain fausserait déjà la lecture immuable. Pendant `apply_transition` et `rollback_transition`, les passages sous `_freeze` tiennent un verrou exclusif sur chaque base.

## Après le correctif

| Opération | Durée |
|---|---|
| `_database_hash` sur la base seule | 14,83 s |
| Un passage `_protected` sans cache | 13,59 s |
| `prepare_plan` | **16,76 s** |
| RSS pic | 428 Mo (−43 %) |

Mesure d'un premier run sur un hôte peu chargé. Le seuil du test chronométré est de 26 s ; il est justifié par les mesures répétées de la section suivante.

## Budgets voisins

| Budget | Valeur | Constat |
|---|---|---|
| Lignes par table | 1 000 000 | Inchangé ; la 1 000 001ᵉ ligne est refusée (`transition row budget exceeded`). Il borne aussi la mémoire du passage : une seule liste de 1 000 000 empreintes vit à la fois. |
| Octets de l'état | 1 000 000 000 | Inchangé ; refus au-delà (`transition byte budget exceeded`). Extrapolation linéaire, non mesurée : `prepare_plan` ≈ 16,76 × 1e9 / 7,77e8 ≈ 21,6 s, encore sous 30 s. |
| Fichiers | 8192 | Inchangé ; refus au-delà (`transition file budget exceeded`). Le compteur accepte au plus 8192 entrées (fichiers et répertoires) dans worker et supervisor ; le fichier launch est ajouté ensuite. Le cache n'ajoute qu'un `stat` par base. |

Aucun budget n'est relevé.

## Opérations `_bounded` ultérieures (mesurées)

Test `ScaledApplyTransitionTests`, même base et même machine. Pour ces tests, la base est **copiée** dans le fixture, pas liée, car `apply_transition` ouvre chaque base en écriture sous `_freeze`. Le chronomètre exclut la copie. Lancement par `.venv/bin/python` (le même environnement que `uv run`).

| Opération | Mode | Durée | Résultat |
|---|---|---|---|
| `inspect_transition` | complet | 14,24 à 15,38 s | `inspected` |
| `prepare_plan` | compact (volume) | 13,49 à 14,31 s | plan |
| `apply_transition`, première application | compact (volume) | 15,58 à 16,85 s | `completed` |
| `apply_transition`, rejeu après reçu | compact (volume) | 14,10 à 15,02 s | `completed` |
| `rollback_transition` | compact (volume) | 16,66 à 17,14 s | `rolled_back` |
| `apply_transition` | complet (copie fermée, CLI locale) | 30,01 à 30,06 s | **`TimeoutError`**, refus |

RSS pic : 428 à 433 Mo. Durées de trois runs. Dernier run du module complet : `Ran 5 tests in 190.842s` / `OK`. Ces trois premiers runs ont été faits sur un hôte peu chargé ; voir les mesures répétées ci-dessous pour le seuil retenu.

**Mesures répétées et seuil du test (revue de Stella, 05/12).** Stella a mesuré `apply` à 20,69 s en mode compact, au-dessus de l'ancien seuil de 20 s. J'ai donc relancé chaque test d'échelle cinq fois de suite, au premier plan, sans `libnosync`, sur l'hôte partagé des agents (Ryzen 5 3600, 12 vCPU, charge moyenne de 3,8 à 4,4 due aux autres agents) :

| Opération | 5 passages (s) | Médiane | Maximum | Marge sous 30 s au maximum |
|---|---|---|---|---|
| `prepare_plan` (lien immuable) | 19,44 ; 20,00 ; 18,47 ; 19,27 ; 19,72 | 19,44 s | 20,00 s | 10,0 s |
| `prepare_plan` compact | 23,89 ; 18,60 ; 21,05 ; 17,07 ; 17,28 | 18,60 s | 23,89 s | 6,1 s |
| `apply_transition` compact | 18,31 ; 19,32 ; 23,44 ; 18,01 ; 20,55 | 19,32 s | 23,44 s | 6,6 s |
| rejeu compact | 19,36 ; 17,81 ; 20,32 ; 20,75 ; 18,98 | 19,36 s | 20,75 s | 9,3 s |
| `rollback_transition` compact | 21,34 ; 21,22 ; 19,67 ; 20,79 ; 19,23 | 20,79 s | 21,34 s | 8,7 s |

Sur ces 30 échantillons, les durées vont de 17,07 à 23,89 s, avec une médiane de 19,4 s. Les mêmes opérations prenaient 13,5 à 17,1 s lors des premiers runs. L'écart vient de la charge de l'hôte, le code n'ayant pas changé. Avec le seuil de 20 s, 10 des 30 échantillons atteignaient ou dépassaient 20 s. Le seuil `PLAN_SECONDS` passe donc à **26 s**, 2,1 s au-dessus du maximum observé, et garde une **marge explicite de 4 s (13 %) sous la borne de 30 s**. La borne et les budgets ne changent pas. Le test compact vérifie aussi désormais `prepare_s`. Contrôle après ajustement : `Ran 4 tests in 134.946s` / `OK` (apply 18,20 s, rejeu 18,49 s, rollback 18,80 s, `prepare_plan` 18,58 s).

**Chemin de production.** `paper_cloud_install.py` et `paper_cloud_update.py` appellent `apply_transition` à l'intérieur de `volume_cutover_layout`, donc en mode compact. Ce chemin tient dans la borne à 774 Mo sans autre changement. Un seul passage complet est fait sur l'état ; les passages suivants sont servis par le cache, et la copie de rollback ne contient que les six composants de liaison.

**Mode complet : limite mesurée, non corrigée.** Sans borne, le profil d'une application complète est le suivant (42,96 s au total) :

| Phase | Durée |
|---|---|
| Passage `_protected` sur la source | 14,83 s |
| Passage sous `_freeze` | 0,19 s (cache) |
| Copie de rollback de tout l'état (`backup`, pas de 64 pages, puis fsync) | 11,0 s |
| Passage `_protected` sur la copie de rollback (nouveaux fichiers, donc sans cache) | 15,94 s |
| Six composants, reçus et passage final | 0,25 s |

Deux passages logiques complets et une copie de 777 Mo ne tiennent pas dans 30 s, même avec le hachage accéléré. Le refus ne publie aucune intention et ne modifie aucune entrée : le test le vérifie (`audit_dir` absent, `_protected` égal au plan). Je n'ai pas relevé la borne et n'ai pas affaibli la vérification de la copie : les deux exigeraient une décision de périmètre. Pistes, par ordre de simplicité :

1. Documenter que le mode complet est réservé aux états de moins d'environ 500 Mo (extrapolation : 42,96 s × 500/777 ≈ 27,6 s, donc à mesurer), et passer par le mode compact au-delà.
2. Vérifier la copie de rollback par comparaison d'octets avec la source verrouillée plutôt que par un second passage logique. Cette piste change la nature de la preuve, donc demande une revue.

**Constat annexe, antérieur à LAT-207.** Après le refus par dépassement, le répertoire de préparation `.<audit>-prepare-*` reste sur disque : **776 762 313 octets** mesurés. `_prepare_audit` ne le supprime pas en cas d'exception. Aucune intention n'est publiée, donc aucun état n'est faussé. En revanche, l'espace disque n'est pas rendu, ce qui pèse sur un volume. Je le signale sans le corriger, car il sort du périmètre de ce ticket.

**Décision de coordination (Keola, 05/12, périmètre LAT-205).**

- Mode complet : la borne de 30 s est conservée. Le refus à environ 777 Mo (43 s mesurées sans borne) est la limite documentée de cette livraison. La vérification de la copie n'est pas remplacée et la borne n'est pas relevée. Le chemin compact de la commande standard (`paper_cloud_install`/`paper_cloud_update`) reste celui à valider en revue.
- Répertoire de préparation après refus : résidu de 776 762 313 octets. Scénario : `apply_transition` en mode complet (copie fermée, CLI locale) sur un état d'environ 777 Mo, `TimeoutError` à 30 s pendant `_prepare_audit`, le répertoire `.<audit>-prepare-*` reste à côté de l'audit. Transmis à LAT-208 (pic disque). Aucun nettoyage automatique dans cette livraison : il demande une analyse séparée des garanties de reprise et de conservation des preuves.

## Reproduire

```
uv run python tests/release_transition_scale.py build .test-tmp-lat207/scale.sqlite
HERMES_LAT207_SCALE_DB=$PWD/.test-tmp-lat207/scale.sqlite TMPDIR=$PWD/.test-tmp-lat207 \
    PYTHONPATH=$PWD/tests:$PWD uv run python -m unittest test_paper_release_transition_scale
```

## Suite Linux complète (commit 489f406, code inchangé depuis)

199 modules `tests/test_*.py`, exécutés au premier plan par parties de moins de 10 min (`PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest MODULES`, `libnosync` en préfixe pour les parties lancées le 05/12 après 09:13 UTC). Le module d'échelle se saute sans `HERMES_LAT207_SCALE_DB` ; il est mesuré à part ci-dessus.

| Partie | Modules | Résultat |
|---|---|---|
| p00 | 37 premiers (`test_a*` à `test_cloud_model_credentials`) | `Ran 391 tests in 401.054s` / `OK (skipped=3)` |
| q00 | 24 | `Ran 183 tests in 17.523s` / `OK` |
| q01 | 23 | `Ran 323 tests in 50.413s` / `OK` |
| q02a | 10 (`test_paired_primary` à `test_paired_worker`, un par un) | 82 tests, tous `OK` (le plus long : `test_paired_report_horizon`, 229,7 s) |
| q02b | `test_paired_worker_long_replay` seul | `Ran 2 tests in 145.818s` / `OK` |
| q02c | 8 (`test_paper_archive_repack` à `test_paper_cloud_release_transition`) | `Ran 60 tests in 7.979s` / `OK` |
| q03 | 17 | `Ran 171 tests in 81.038s` / `OK (skipped=8)` |
| q04 | 16 | `Ran 148 tests in 252.141s` / `OK (skipped=3)` |
| q05 | 22 (dont `test_quote_checkpoint`) | `Ran 283 tests in 133.066s` / `OK` |
| q06 | 21 | `Ran 321 tests in 58.151s` / `OK` |
| q07 | 20 | `Ran 222 tests in 36.812s` / `OK` |

Total : 2 186 tests, aucun échec ni erreur. `test_quote_checkpoint` passe ici sans `CapacityUnavailable`. Un premier lancement de `test_paired_worker_long_replay` au sein d'une partie groupée a été interrompu par la fin du run Paperclip (aucun résultat) ; il a été relancé seul.

### Manifeste des 199 modules

Liste de référence : `ls tests/test_*.py | sort`, soit 199 modules distincts. Chaque partie est une tranche contiguë de ce tri ; les tranches ne se recouvrent pas et couvrent les positions 1 à 199. Les journaux bruts des parties groupées ont disparu avec le répertoire temporaire de leur run ; les listes ci-dessous sont reconstruites depuis ce tri, qui retrouve exactement toutes les bornes et tous les effectifs consignés au moment des runs (37, 24, 23, 10, 1, 8, 17, 16, 22, 21, 20). Les résultats sont ceux consignés alors, sans nouveau lancement. Le module d'échelle (`test_paper_release_transition_scale`, position 124) est dans q04 et s'y saute sans `HERMES_LAT207_SCALE_DB` ; `test_quote_checkpoint` (position 155) est dans q05.

**p00** — modules 1 à 37 du tri (37 modules) ; résultat : `Ran 391 tests in 401.054s` / `OK (skipped=3)`

```
PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest test_archive_account_history test_archive_account_restore test_archive_capacity test_archive_capture_progress test_archive_certificate test_archive_coordinator test_archive_fixture_cleanup test_archive_journal test_archive_nonce test_archive_nonce_transport test_archive_protective_capture test_archive_protective_export test_archive_protective_receiver test_archive_protective_session test_archive_protective_source test_archive_protective_transport test_archive_protective_witness test_archive_protective_worker test_archive_quote_retention test_archive_receiver test_archive_receiver_export test_archive_recovery_cut test_archive_review test_archive_shared_history test_archive_shared_resolver test_archive_snapshot test_archive_store test_archive_supervisor_recovery test_archive_transfer test_archive_witness test_archive_witness_socket test_archive_witness_source test_archive_witness_transport test_archive_witness_worker test_archive_worker test_artifacts test_cloud_model_credentials
```

**q00** — modules 38 à 61 du tri (24 modules) ; résultat : `Ran 183 tests in 17.523s` / `OK`

```
PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest test_cloud_supervisor_launch test_collector_entry_history test_colocated test_control test_control_api test_control_auth test_control_client test_control_server test_costs test_crowding_study test_current_venue_execution test_current_venue_reporting test_current_venue_review test_current_venue_worker test_daily_breakout test_discord_bot test_domain test_entry_contracts test_entry_cost_reserve test_exchange test_execution test_execution_parity test_execution_service test_fetch_historical_data
```

**q01** — modules 62 à 84 du tri (23 modules) ; résultat : `Ran 323 tests in 50.413s` / `OK`

```
PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest test_funding_carry test_funds test_global_reflection test_hermes_watch_cadence test_hypothesis_repair test_journal_storage test_live_cycle test_loop_funds test_market_capture test_market_data test_model_access_refresh test_model_runner test_monthly_rotation test_native_supervisor_launcher test_notification_cadence test_notifications test_operational_scripts test_paired_cost_stress test_paired_inception test_paired_order_feasibility test_paired_packet_storage test_paired_paper test_paired_performance_report
```

**q02b** — modules 95 à 95 du tri (1 modules) ; résultat : `Ran 2 tests in 145.818s` / `OK`

```
PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest test_paired_worker_long_replay
```

**q02c** — modules 96 à 103 du tri (8 modules) ; résultat : `Ran 60 tests in 7.979s` / `OK`

```
PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest test_paper_archive_repack test_paper_backup test_paper_boot test_paper_candidate_check test_paper_cloud_auth test_paper_cloud_install test_paper_cloud_maintenance test_paper_cloud_release_transition
```

**q03** — modules 104 à 120 du tri (17 modules) ; résultat : `Ran 171 tests in 81.038s` / `OK (skipped=8)`

```
PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest test_paper_cloud_service test_paper_compact_history test_paper_discord_format_update test_paper_discord_transition test_paper_entry_history_release_transition test_paper_handoff test_paper_history_retention test_paper_local_transport test_paper_lot1_source_update test_paper_notification_capture test_paper_notifications test_paper_offline test_paper_offline_reflection test_paper_pilot_launcher test_paper_pilot_source_update test_paper_publication test_paper_recovery_release_transition
```

**q04** — modules 121 à 136 du tri (16 modules) ; résultat : `Ran 148 tests in 252.141s` / `OK (skipped=3)`

```
PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest test_paper_release_transition test_paper_release_transition_cross_host test_paper_release_transition_integration test_paper_release_transition_scale test_paper_reliability_release_transition test_paper_safety test_paper_safety_worker test_paper_service_health test_paper_snapshot_release_transition test_paper_storage_limit_transition test_paper_storage_recovery test_paper_strategy_proposal test_paper_supervisor_health test_paper_supervisor_recovery test_paper_supervisor_service test_persistence
```

**q05** — modules 137 à 158 du tri (22 modules) ; résultat : `Ran 283 tests in 133.066s` / `OK`

```
PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest test_pilot_market test_pilot_paper test_pilot_replay test_pnl_graph test_position_viewer test_positions test_primary_candidate test_profitability test_profitability_experiments test_proposal_transport test_prospective_execution test_protective_stops test_providers test_publication_timeline test_pull_paper_backup test_qualification test_qualification_evidence test_qualification_runner test_quote_checkpoint test_quote_checkpoint_state test_quote_control_segment test_quote_plan_prefix
```

**q06** — modules 159 à 179 du tri (21 modules) ; résultat : `Ran 321 tests in 58.151s` / `OK`

```
PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest test_quote_retention_worker test_recette_alert_demo test_recette_evidence test_recette_fingerprint test_recette_incident_replay test_recette_service test_recette_status_report test_reconciliation test_reflection_outcomes test_reflection_supervision test_release_transition_fixture test_return_validation test_risk test_score_reflect test_signal_quality test_snapshot_plus_names test_snapshot_publication_window test_storage_admission test_storage_alerts test_storage_projection test_storage_recovery
```

**q07** — modules 180 à 199 du tri (20 modules) ; résultat : `Ran 222 tests in 36.812s` / `OK`

```
PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest test_strategy_registry test_supervised_watcher test_supervisor_budget test_supervisor_launch test_supervisor_lifecycle test_supervisor_snapshot_retry test_supervisor_sync test_supervisor_usage_feed test_supervisor_usage_source test_training_decimal test_training_loop test_venue_candidate test_venue_constraints test_viewer_data test_wallet_cost_accrual test_wallet_metrics test_wallet_observer test_wallet_worker_integration test_worker_archive_boundary test_worker_recovery
```

**q02a** — modules 85 à 94 (10 modules), lancés un par un. Les sorties individuelles d'origine n'ayant pas été conservées, ces 10 modules ont été relancés un par un le 05/12 sur `732f152` (code de `scripts/` et `hermes_trading/` identique à `489f406`), au premier plan, `libnosync` en préfixe :

```
LD_PRELOAD=/paperclip/tools/nosync/libnosync.so TMPDIR=$PWD/.test-tmp-lat207/q02a PYTHONPATH=$PWD/tests:$PWD .venv/bin/python -m unittest MODULE
```

| Module | Résultat |
|---|---|
| `test_paired_primary` | `Ran 9 tests in 0.013s` / `OK` |
| `test_paired_primary_archive` | `Ran 4 tests in 148.748s` / `OK` |
| `test_paired_primary_finance` | `Ran 6 tests in 11.164s` / `OK` |
| `test_paired_primary_supervision` | `Ran 10 tests in 9.602s` / `OK` |
| `test_paired_report_history` | `Ran 4 tests in 22.906s` / `OK` |
| `test_paired_report_horizon` | `Ran 1 test in 268.672s` / `OK` |
| `test_paired_risk` | `Ran 3 tests in 0.001s` / `OK` |
| `test_paired_source_validation` | `Ran 10 tests in 4.700s` / `OK` |
| `test_paired_statistics` | `Ran 10 tests in 0.124s` / `OK` |
| `test_paired_worker` | `Ran 25 tests in 10.145s` / `OK` |

Total q02a : 82 tests, tous `OK`, comme au premier passage. `test_paired_report_horizon` prend 268,7 s ici contre 229,7 s au premier passage, sous la charge de l'hôte partagé.
