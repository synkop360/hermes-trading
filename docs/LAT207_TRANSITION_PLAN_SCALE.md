# LAT-207 : plan de transition à 774 Mo (défaut 2)

Mesures du 2026-12-05 sur un état entièrement synthétique, sans aucune copie d'un état installé.

## Environnement

WSL2, noyau Linux 6.18, 12 vCPU, disque SSD, CPython 3.11.18 et SQLite intégré, lancés par `uv run`. Un seul processus, au premier plan.

## État synthétique

Le générateur est `tests/release_transition_scale.py` (graine 207). Il refuse tout chemin hors de `.test-tmp*/`. La base est ajoutée au fixture natif `NativeTransitionFixture` sous `worker/adaptive_200/synthetic_history.sqlite`, par lien physique, et n'est lue qu'en mode immuable.

| Mesure | Valeur |
|---|---|
| Cible | 774 030 213 octets |
| Fichier SQLite | 774 619 136 octets (page_size 4096, page_count 189 116) |
| État total hors launch (worker + supervisor) | 776 762 268 octets |
| `synthetic_quotes` | 1 000 000 lignes : INTEGER, TEXT, INTEGER, REAL, REAL, INTEGER ; 55,3 Mo de charge utile |
| `synthetic_journal` | 1 000 000 lignes : JSON de 12 à 36 réels et texte de 40 à 160 caractères, distribution uniforme ; 469,8 Mo |
| `synthetic_snapshots` | 117 000 lignes : BLOB aléatoire de 400 à 2200 octets, REAL ou NULL (1 ligne sur 5) ; 153,9 Mo |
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

Le seuil du test chronométré est de 20 s, soit un tiers de marge sous la borne de 30 s. La marge mesurée est de 13,2 s (44 %).

## Budgets voisins

| Budget | Valeur | Constat |
|---|---|---|
| Lignes par table | 1 000 000 | Inchangé ; la 1 000 001ᵉ ligne est refusée (`transition row budget exceeded`). Il borne aussi la mémoire du passage : une seule liste de 1 000 000 empreintes vit à la fois. |
| Octets de l'état | 1 000 000 000 | Inchangé ; refus au-delà (`transition byte budget exceeded`). Extrapolation linéaire, non mesurée : `prepare_plan` ≈ 16,76 × 1e9 / 7,77e8 ≈ 21,6 s, encore sous 30 s. |
| Fichiers | 8192 | Inchangé ; refus au-delà (`transition file budget exceeded`). Le cache n'ajoute qu'un `stat` par base. |

Aucun budget n'est relevé.

## Opérations `_bounded` ultérieures

| Opération | Passages complets sur l'état |
|---|---|
| `inspect_transition` | Un seul passage `_protected` : environ 14 s à cette taille. |
| `apply_transition`, mode compact du volume (`volume_cutover_layout`) | Trois passages sur l'état, dont le premier seul est complet ; les deux suivants servent le cache. Seules les bases de liaison modifiées sont recalculées. Le dernier passage porte sur la copie de rollback des six composants seulement. Raisonnement sur le code, non mesuré à cette taille. |
| `apply_transition`, mode non compact | Copie de rollback complète (API backup) et passage complet sur cette copie, en plus du passage initial. **Non mesuré à 774 Mo ; risque de dépasser 30 s.** C'est la prochaine livraison. |
| `rollback_transition` | Même schéma que `apply_transition` en mode compact. |

## Reproduire

```
uv run python tests/release_transition_scale.py build .test-tmp-lat207/scale.sqlite
HERMES_LAT207_SCALE_DB=$PWD/.test-tmp-lat207/scale.sqlite TMPDIR=$PWD/.test-tmp-lat207 \
    PYTHONPATH=$PWD/tests:$PWD uv run python -m unittest test_paper_release_transition_scale
```
