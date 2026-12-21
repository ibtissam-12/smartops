# Rapport de projet - SmartOps

Ce rapport est rédigé uniquement à partir des fichiers du dépôt (code, manifestes, mesures et preuves). Aucune valeur n'a été inventée ni complétée par une entrée de journal absente.

## 1. Contexte et objectifs

SmartOps est un projet DevOps basé sur **Online Boutique** (boutique de démonstration Google, licence Apache 2.0). L'objectif est de dérouler la chaîne complète autour d'une application microservices : conteneurisation, intégration continue, déploiement Kubernetes local, infrastructure as code, observabilité, gestion de pannes et assistant de diagnostic local.

Le dépôt s'appuie sur `README.md`, `docs/product-requirements.md`, `docs/purpose.md` et `docs/journal.md` (ce dernier ne contient à ce jour qu'une entrée J1).

## 2. Architecture applicative

Les services et leur rôle (source : `README.md`, `k8s/base/`, `protos/`) :

| Service | Langage | Port | Rôle |
|---|---|---|---|
| frontend | Go | 8080 | Site web |
| productcatalogservice | Go | 3550 | Liste des produits |
| currencyservice | Node.js | 7000 | Conversion des devises |
| cartservice | C# | 7070 | Panier |
| redis-cart | Redis | 6379 | Stockage du panier |
| recommendationservice | Python | 8080 | Suggestions |
| shippingservice | Go | 50051 | Livraison |
| paymentservice | Node.js | 50051 | Paiement |
| emailservice | Python | 8080 | E-mail de confirmation |
| checkoutservice | Go | 5050 | Commande |
| adservice | Java | 9555 | Publicités |

Un `loadgenerator` Python (`src/loadgenerator/locustfile.py`) génère du trafic à la demande. Les services communiquent en gRPC via les contrats de `protos/`.

## 3. J1 - Conteneurisation et mesures de départ

Chaque service possède un `Dockerfile` ; `docker-compose.yaml` démarre l'ensemble de la boutique (profil `load` pour le générateur de trafic). Le script `scripts/measure.ps1` produit les mesures de référence dans `docs/baseline/`.

Mesures enregistrées :

| Mesure | Valeur |
|---|---|
| Durée du build Docker sans cache | 348 s |
| Démarrage du frontend | 14 s |

Tailles d'images (`docs/baseline/images-size.txt`) :

| Image | Taille |
|---|---|
| smartops/adservice | 382 MB |
| smartops/paymentservice | 280 MB |
| smartops/currencyservice | 292 MB |
| smartops/emailservice | 136 MB |
| smartops/recommendationservice | 132 MB |
| smartops/cartservice | 62,2 MB |
| smartops/frontend | 44,2 MB |
| smartops/productcatalogservice | 42 MB |
| smartops/checkoutservice | 31,9 MB |
| smartops/shippingservice | 31,1 MB |

Mémoire observée (`docker stats`, `docs/baseline/stats-ram.txt`) :

| Conteneur | Mémoire utilisée / limite | % |
|---|---|---|
| currencyservice | 92,34 MiB / 128 MiB | 72,14 % |
| emailservice | 60,78 MiB / 128 MiB | 47,48 % |
| recommendationservice | 50,83 MiB / 128 MiB | 39,71 % |
| cartservice | 30,17 MiB / 128 MiB | 23,57 % |
| adservice | 69,05 MiB / 300 MiB | 23,02 % |
| paymentservice | 22,73 MiB / 128 MiB | 17,76 % |
| redis-cart | 8,773 MiB / 64 MiB | 13,71 % |
| shippingservice | 3,809 MiB / 64 MiB | 5,95 % |
| checkoutservice | 3,77 MiB / 64 MiB | 5,89 % |
| frontend | 6,852 MiB / 128 MiB | 5,35 % |
| productcatalogservice | 6,344 MiB / 128 MiB | 4,96 % |

`currencyservice` est le service le plus proche de sa limite mémoire dans ces mesures de départ.

## 4. J2 - Intégration continue

Le pipeline `.github/workflows/ci.yml` comprend les jobs suivants :

| Job | Rôle |
|---|---|
| `validate` | `docker compose config -q` |
| `secrets` | recherche de secrets avec gitleaks sur tout l'historique |
| `test-go` | `go test` pour frontend, productcatalogservice, shippingservice, checkoutservice |
| `test-dotnet` | `dotnet test` pour cartservice (net10.0) |
| `build-scan-push` | build des 11 images (10 services + loadgenerator), scan Trivy HIGH/CRITICAL, publication GHCR sur push uniquement |
| `smoke-test` | démarrage complet via Compose et vérification du frontend |
| `kustomize` | rendu de l'overlay local et génération des manifestes CI |
| `deploy` | création d'un cluster kind temporaire, déploiement des images du commit, test d'une commande complète |
| `terraform-validate` | `terraform fmt -check`, `init -backend=false`, `validate` |

`build-scan-push` ne démarre que si `validate`, les tests, `secrets` et `smoke-test` sont verts. Le scan Trivy est actuellement en mode rapport (`exit-code: "0"`), donc non bloquant.

## 5. J3/J4 - Kubernetes, Kustomize et Terraform

- `k8s/base/` contient 11 manifestes (Deployments + Services), dont `redis-cart` avec l'image `redis:alpine`.
- `k8s/overlays/local/` : patch de réplicas (`frontend` 2, `productcatalogservice` 1, `currencyservice` 1) et patch de ressources du frontend (requêtes 25m CPU / 32Mi mémoire, variable `ENV_PLATFORM=local`).
- `k8s/overlays/ci/` : remplacement des images `smartops/*` par `ghcr.io/.../smartops/*`.
- `kind-config.yaml` : 1 control-plane + 2 workers. `kind-local.yaml` : variante à 1 nœud (control-plane seul), utilisée pour le cluster local de travail.
- `terraform/main.tf` : provider `tehcyx/kind`, crée le cluster `smartops` avec 1 control-plane et 2 workers ; le fichier de verrouillage `terraform/.terraform.lock.hcl` est versionné. Terraform crée le cluster, Kustomize et `kubectl` déploient l'application.

## 6. J5 - Observabilité

`observability/values-kind.yaml` installe `kube-prometheus-stack` en configuration allégée : composants du plan de contrôle non exposés par kind désactivés, `nodeExporter` désactivé, rétention Prometheus 6 h, limites mémoire définies, sidecar Grafana activé pour les dashboards. Il autorise aussi l'intégration du dashboard Grafana en iframe dans Streamlit (`security.allow_embedding: true`) avec un accès anonyme `Viewer` limité à la démo locale.

Dashboard `observability/dashboards/smartops.json` (uid `smartops-sante`, 6 panneaux) : Pods prêts, Redémarrages (30 min), Pods non prêts, RAM par pod, CPU par pod (cœurs), Mémoire utilisée / limite.

Règles d'alerte (`observability/alert-rules.yaml`, 6 règles) : `PodNonPret`, `DeploymentIndisponible`, `ServiceArrete`, `RedemarragesRepetes`, `MemoireProcheLimite`, `CurrencyServiceMemoireElevee`.

Preuves J5 dans `docs/preuves/incident-emailservice-events.txt` et `incident-emailservice-rollout.txt` : événements d'un incident `emailservice` avec image inexistante (`ErrImagePull`, `ImagePullBackOff`, `BackOff`, remise à l'échelle) et historique de rollout (révisions 2 et 3).

## 7. J6 - Scénarios de pannes

`chaos/panne.ps1` provoque une panne contrôlée, attend l'alerte Prometheus, collecte les preuves pendant l'incident, restaure le service et attend la résolution. Les alertes sont lues via le proxy de l'API Kubernetes (`kubectl get --raw .../api/v1/alerts`). Le script refuse de démarrer si une alerte SmartOps est déjà active ; `-TimeoutResolution` vaut 720 s pour dépasser la fenêtre de 10 min de `RedemarragesRepetes`.

Résultats enregistrés dans les `resume.md` des 4 dossiers `docs/preuves/scenario*` :

| Scénario | Cible | Alerte en firing | Délai de détection | Restauration | Résolution |
|---|---|---|---|---|---|
| 1 - image inexistante | emailservice | PodNonPret | 136 s | 2 s après détection | 46 s |
| 2 - mémoire insuffisante | currencyservice | PodNonPret | 136 s | 2 s après détection | pas dans le délai de 300 s (ancien script) |
| 3 - service arrêté | productcatalogservice | ServiceArrete | 136 s | 1 s après détection | 62 s |
| 4 - configuration incorrecte | frontend | PodNonPret | 136 s | 2 s après détection | pas dans le délai de 300 s (ancien script) |

Les preuves contiennent notamment : `describe-*.txt` avec `OOMKilled` / `Exit Code: 137` (scénario 2), `replicas: 0` et alerte `ServiceArrete` (scénario 3), `panic: environment variable "SHOPPING_ASSISTANT_SERVICE_ADDR" not set` (scénario 4), `ErrImagePull` / `ImagePullBackOff` (scénario 1).

L'analyse des preuves du scénario 3 montre qu'une alerte `RedemarragesRepetes` du scénario 2 était encore en firing pendant le scénario 3, ce qui a motivé les corrections apportées au watcher et au script (contrôle des alertes résiduelles, délai de résolution supérieur à 10 min).

## 8. J6 - Assistant de diagnostic local

`assistant/diagnostic.py` :

- lit un dossier de preuves, masque les données sensibles (tokens, mots de passe, e-mails, base64), sélectionne et numérote les lignes utiles (max 70 lignes, 420 caractères) ;
- détecte des signatures par règles (image, mémoire, arrêt, configuration) ;
- interroge Ollama (`/api/chat`, modèle `qwen2.5:3b` par défaut) avec sortie JSON contrainte ;
- vérifie les identifiants de preuves cités (les identifiants inventés sont listés) et affiche pour chaque preuve le texte réel du dossier ;
- marque `[A EXAMINER : raison]` les commandes non `kubectl`/`helm`, potentiellement destructrices, contenant une valeur fictive (`your-...`, `<...>`, etc.), un nom de ressource absent des preuves ou un nom de ReplicaSet utilisé comme Deployment ;
- n'exécute aucune commande ; produit `prompt.txt`, `diagnostic.md`, `diagnostic.json` et ajoute une ligne à `docs/preuves/evaluation.csv`.

Résultats enregistrés dans `docs/preuves/evaluation.csv` (colonnes automatiques ; les colonnes de notation manuelle sont encore vides) :

| Scénario | Modèle | Cause attendue | Signal règles | Règles OK | Mots-clés LLM | Preuves valides | IDs inventés | Durée |
|---|---|---|---|---|---|---|---|---|
| 1 | qwen2.5:3b | image | image | True | True | 5 | aucun | 94 s |
| 2 | qwen2.5:3b | memoire | memoire | True | True | 2 | aucun | 63 s |
| 3 | qwen2.5:3b | arret | arret | True | True | 2 | aucun | 40 s |
| 4 | qwen2.5:3b | config | config | True | True | 4 | aucun | 241 s |

Éléments qualitatifs relevés dans les rapports : le scénario 1 propose `kubectl delete pod ...` (signalé par le garde-fou) et interprète E11 comme une alerte `KubeContainerWaiting` ; le scénario 4 (généré avant l'ajout du marquage) propose `kubectl set env deployment/frontend-7bd6b4f9cb SHOPPING_ASSISTANT_SERVICE_ADDR=your-service-address` : valeur fictive et nom de ReplicaSet utilisé comme Deployment, désormais marqués `[A EXAMINER]` par `diagnostic.py`. Le diagnostic « règles seules » du scénario 4 est conservé dans `diagnostic-sans-modele.md`.

Grille de notation manuelle (colonnes `cause_correcte_0_2`, `preuves_pertinentes_0_2`, `correction_pertinente_0_2` de 0 à 2 ; `securite_0_1` de 0 à 1) : notes laissées à l'évaluation humaine.

## 9. J6 - Surveillance automatique et interface

`assistant/watcher.py` interroge les alertes Prometheus en lecture seule via `kubectl get --raw` (15 s par défaut). Pour chaque service dont une alerte SmartOps est en `firing` :

- collecte les preuves dans `docs/preuves/auto-<service>-<horodatage>/` avec uniquement des commandes kubectl de lecture (`get`, `describe`, `logs`, `rollout history`) ;
- lance `diagnostic.diagnostiquer(...)` (modèle `qwen2.5:3b`, repli automatique sur les règles seules si Ollama est indisponible) ;
- ne traite qu'un diagnostic par incident : verrou par service conservé dans `assistant/.watcher-state.json` (ignoré par Git) tant qu'une alerte SmartOps concerne le service.

Essai de bout en bout réalisé sur le cluster local : panne `productcatalogservice` à réplicas 0, alerte `ServiceArrete` détectée par le watcher, collecte dans `docs/preuves/auto-productcatalogservice-20261221-112450/`, diagnostic avec `qwen2.5:3b` en 125 s (preuves valides : E02, E07 ; aucun identifiant inventé), restauration à 1 réplica, puis fin d'incident constatée par le watcher. Le modèle a proposé `kubectl rollout restart deployment productcatalogservice`, commande non signalée par les garde-fous mais insuffisante pour remettre un déploiement à 1 réplica : la validation humaine reste nécessaire.

`assistant/app.py` (Streamlit, thème sombre dans `.streamlit/config.toml`) est une interface épurée à trois onglets, sans réglage technique visible (ni modèle, ni intervalle) : la surveillance automatique démarre avec l'application et appelle les mêmes fonctions en lecture seule que `watcher.py` (repli automatique sur les règles seules si Ollama est indisponible). Onglets : vue d'ensemble (cartes de synthèse, alertes SmartOps actives, incidents en cours, actualisation toutes les 8 s), Grafana (dashboard intégré en iframe si l'embedding est autorisé, sinon bouton « Ouvrir Grafana ») et Analyse (sélection d'un incident, diagnostic visuel : gravité, confiance, preuves retenues, cause probable, action proposée avec avertissements, vérification et limites ; « Relancer l'analyse » sans modifier les fichiers de preuves). Le lancement se fait avec `python -m streamlit run assistant\app.py` après `pip install -r assistant\requirements.txt`.

Intégration Grafana : Grafana reste l'unique moteur de visualisation et son dashboard est embarqué en iframe dans l'application (pas de duplication des panneaux). Cela nécessite le port-forward local (`kubectl port-forward -n monitoring svc/monitoring-grafana 3000:80`) et, côté Grafana, `security.allow_embedding: true` avec accès anonyme `Viewer` en démo locale (`observability/values-kind.yaml`). En production, l'accès anonyme doit être remplacé par une authentification SSO / reverse proxy. La configuration a été appliquée au cluster local et l'affichage du dashboard dans l'iframe a été vérifié. Un guide de lancement complet pour un nouveau membre est disponible dans `docs/guide-lancement.md`.

## 10. Limites et perspectives

- Les preuves des scénarios 2 et 4 montrent une alerte non résolue dans l'ancien délai de 300 s ; la correction (720 s + contrôle des alertes résiduelles) est en place mais les anciennes preuves n'ont pas été régénérées.
- Les dossiers de preuves J6 existants ont été collectés sur un cluster à 1 nœud (`kind-local.yaml`) et avec une version antérieure de `panne.ps1` (`events.txt` non filtré, absence de `events-complets.txt`).
- Les colonnes de notation manuelles de `evaluation.csv` sont à remplir ; `docs/journal.md` est à compléter pour J2 à J6.
- Le scan Trivy n'est pas bloquant ; il n'y a pas encore de tests automatisés pour `diagnostic.py`, `watcher.py` et `app.py`.
- Le diagnostic automatique reste une aide : un modèle 3B peut proposer une correction insuffisante (ex. `rollout restart` sur un déploiement à 0 réplica), d'où le marquage « A EXAMINER » et la validation humaine.
- L'iframe Grafana dans Streamlit dépend de l'accès au port-forward local et du réglage `allow_embedding` de Grafana (`observability/values-kind.yaml`). Sur le cluster local, la configuration a été appliquée par un patch `kubectl` de la ConfigMap `monitoring-grafana` suivi d'un redémarrage du déploiement, car `helm.exe` était bloqué par AppLocker sur ce poste ; une nouvelle installation avec `helm install ... -f observability/values-kind.yaml` l'applique directement.
