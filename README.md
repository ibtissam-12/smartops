# SmartOps

> **Nouveau membre / première installation :** suivre le guide pas à pas [`docs/guide-lancement.md`](docs/guide-lancement.md). Il couvre les prérequis, l'installation complète, le lancement quotidien, les vérifications, un parcours de test de bout en bout et le dépannage.

## 1. L'application

SmartOps est un projet DevOps basé sur **Online Boutique**, la boutique en ligne de démonstration de Google ([microservices-demo](https://github.com/GoogleCloudPlatform/microservices-demo), licence Apache 2.0). On peut parcourir les produits, remplir un panier et passer une commande (paiement et e-mail simulés). Les services communiquent entre eux en gRPC (contrats dans `protos/`).

| Service | Langage | Port | Rôle |
|---|---|---|---|
| frontend | Go | 8080 | Le site web |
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

Un `loadgenerator` (Python) peut simuler des visiteurs.

Environnement utilisé : Windows, PowerShell, Docker Desktop. Toutes les commandes se lancent à la racine du projet.

## 2. Docker et CI

Chaque service a son `Dockerfile`. `docker-compose.yaml` lance toute la boutique.

```powershell
$env:COMPOSE_PARALLEL_LIMIT = 2
docker compose up -d --build
docker compose ps
```

Boutique : http://localhost:8080

```powershell
# Suivre les logs (Ctrl+C pour quitter)
docker compose logs -f frontend checkoutservice

# Couper un service, rafraîchir la boutique, puis le relancer
docker compose stop productcatalogservice
docker compose start productcatalogservice

# Mémoire utilisée
docker stats --no-stream

# Générateur de trafic
docker compose --profile load up -d loadgenerator

# Tout arrêter
docker compose --profile load down
```

Le pipeline (`.github/workflows/ci.yml`) valide le Compose, cherche des secrets, lance les tests, construit et scanne les images, les publie sur GHCR (sur push) et fait un test de fumée. Le job `build-scan-push` ne démarre que si `validate`, les tests, `secrets` **et** `smoke-test` ont réussi.

Les mesures de départ sont dans `docs/baseline/` (script : `scripts/measure.ps1`, qui les remplace à chaque exécution).

## 3. Kubernetes

Objectif : faire tourner la boutique sur un cluster local **kind** avec 1 control-plane et 2 workers (`kind-config.yaml`).

Chaque service a un `Deployment` (maintient les pods en vie) et un `Service` (donne une adresse stable dans le cluster).

### Installer les outils

```powershell
winget install -e --id Kubernetes.kubectl
winget install -e --id Kubernetes.kind
winget install -e --id Helm.Helm
```

Rouvrir le terminal, puis vérifier :

```powershell
docker version
kubectl version --client
kind version
helm version
```

Si `kind` n'est pas reconnu :

```powershell
$kind = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet" -Recurse -Filter "kind*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if ($kind) {
    $dir = $kind.DirectoryName
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    [Environment]::SetEnvironmentVariable("Path", "$userPath;$dir", "User")
    $env:Path += ";$dir"
    kind version
} else {
    "kind.exe introuvable"
}
```

### Créer le cluster et déployer

```powershell
kind create cluster --name smartops --config kind-config.yaml
kubectl get nodes

docker compose build
$services = "frontend","productcatalogservice","currencyservice","cartservice","recommendationservice","shippingservice","paymentservice","emailservice","checkoutservice","adservice"
foreach ($s in $services) { kind load docker-image "smartops/${s}:dev" --name smartops }

kubectl apply -k k8s/overlays/local
kubectl get pods -o wide
kubectl get services
```

Ouvrir la boutique sur http://localhost:8080 (faire d'abord `docker compose down` si le port est pris) :

```powershell
kubectl port-forward service/frontend 8080:80
```

### Expérimenter

```powershell
# Supprimer un pod : Kubernetes en recrée un
kubectl delete pod NOM_DU_POD      # remplacer par un vrai nom
kubectl get pods -o wide

# Changer le nombre de répliques
kubectl scale deployment frontend --replicas=5
kubectl scale deployment frontend --replicas=2

# Logs et diagnostic
kubectl logs deployment/checkoutservice
kubectl describe pod NOM_DU_POD

# Redémarrer progressivement
kubectl rollout restart deployment/frontend
kubectl rollout status deployment/frontend
```

Supprimer le cluster : `kind delete cluster --name smartops`

## 4. Kustomize

Objectif : réutiliser les mêmes manifestes pour plusieurs environnements sans les copier.

```
k8s/
├── base/                       les 11 manifestes communs
│   └── kustomization.yaml
└── overlays/
    ├── local/                  images construites sur le PC
    │   ├── kustomization.yaml
    │   ├── replicas-patch.yaml
    │   └── resources-patch.yaml
    └── ci/                     images publiées sur GHCR
        └── kustomization.yaml
```

- **Patches** (`local`) : `frontend` à 2 répliques, produits et devises à 1, moins de ressources réservées pour le `frontend`, variable `ENV_PLATFORM`.
- **Images** (`ci`) : remplace les images locales par celles de GHCR.
- **CI** : le job `kustomize` met le SHA du commit comme tag et génère les manifestes. Le déploiement est fait par le job `deploy` (section 5).

```powershell
# Afficher le résultat sans déployer
kubectl kustomize k8s/overlays/local
kubectl kustomize k8s/overlays/ci
```

## 5. CD (déploiement continu)

Objectif : déployer et tester la boutique automatiquement après un push (`main`, `devops`, `cd`).

Le job `deploy` de `ci.yml` crée un cluster kind temporaire, déploie les images GHCR du commit avec `k8s/overlays/ci`, puis teste une commande complète. Le cluster est supprimé à la fin du job.

## 6. Terraform

**Objectif :** décrire l'infrastructure dans un fichier (`terraform/main.tf`), puis laisser Terraform la créer : ici un cluster kind avec 1 control-plane et 2 workers.

**Pourquoi l'utiliser :**

- le même cluster peut être recréé à l'identique, sans configuration à la main ;
- la configuration est suivie dans Git comme le code ;
- `terraform plan` montre les changements avant de les appliquer.

Chacun son rôle : **Terraform crée le cluster**, **Kustomize et `kubectl` y déploient l'application**. Le pipeline, lui, crée son cluster avec `kind-config.yaml`.

### Installer

```powershell
winget install -e --id Hashicorp.Terraform
terraform version
```

Rouvrir le terminal si `terraform` n'est pas reconnu.

### Créer le cluster

Cette méthode remplace `kind create cluster`. La première commande supprime le cluster `smartops` s'il a été créé à la main.

```powershell
kind delete cluster --name smartops
cd terraform
terraform init      # télécharge le provider kind
terraform plan      # montre ce qui sera créé
terraform apply     # crée le cluster (répondre yes)
cd ..
kind export kubeconfig --name smartops
kubectl get nodes
```

### Déployer la boutique

```powershell
docker compose build
$services = "frontend","productcatalogservice","currencyservice","cartservice","recommendationservice","shippingservice","paymentservice","emailservice","checkoutservice","adservice"
foreach ($s in $services) { kind load docker-image "smartops/${s}:dev" --name smartops }
kubectl apply -k k8s/overlays/local
kubectl get pods
```

### Supprimer le cluster

```powershell
cd terraform
terraform destroy
cd ..
```

Les fichiers `*.tfstate` et le dossier `.terraform/` ne doivent pas être envoyés sur GitHub (`.gitignore`).

## 7. Monitoring et dashboard (J5)

Le cluster local est supervisé par `kube-prometheus-stack` (Prometheus, Alertmanager, Grafana, kube-state-metrics), installé dans le namespace `monitoring` avec une configuration allégée pour kind.

```powershell
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm install monitoring prometheus-community/kube-prometheus-stack `
  -n monitoring --create-namespace -f observability/values-kind.yaml
```

Les composants du plan de contrôle non exposés par kind (`etcd`, `controller-manager`, `scheduler`, `kube-proxy`) et `nodeExporter` sont désactivés dans `observability/values-kind.yaml`. Prometheus conserve 6 h de métriques.

`values-kind.yaml` configure aussi Grafana pour l'intégration dans Streamlit (`security.allow_embedding: true`, accès anonyme `Viewer` en démo locale uniquement). Sur une installation déjà existante :

```powershell
helm upgrade monitoring prometheus-community/kube-prometheus-stack `
  -n monitoring -f observability/values-kind.yaml --reuse-values
kubectl rollout status deployment/monitoring-grafana -n monitoring
```

Si `helm` est bloqué par une politique locale (AppLocker), la procédure de repli est décrite dans `docs/guide-lancement.md` (annexe A).

### Règles d'alerte

```powershell
kubectl apply -f observability/alert-rules.yaml
```

| Alerte | Condition (résumé) | Sévérité |
|---|---|---|
| `PodNonPret` | pod non prêt depuis plus d'1 min | critical |
| `DeploymentIndisponible` | réplicas disponibles < réplicas demandés depuis plus d'1 min | critical |
| `ServiceArrete` | aucun réplica disponible depuis plus d'1 min | critical |
| `RedemarragesRepetes` | plus de 2 redémarrages en 10 min | warning |
| `MemoireProcheLimite` | mémoire > 80 % de la limite depuis 2 min | warning |
| `CurrencyServiceMemoireElevee` | `currencyservice` > 70 % de sa limite depuis 2 min | warning |

### Dashboard Grafana

Le tableau de bord `observability/dashboards/smartops.json` (uid `smartops-sante`, 6 panneaux : pods prêts, redémarrages 30 min, pods non prêts, RAM par pod, CPU par pod, mémoire utilisée / limite) est chargé par Grafana grâce au label `grafana_dashboard=1` (le sidecar Grafana est activé dans `values-kind.yaml`) :

```powershell
kubectl create configmap smartops-dashboard -n monitoring `
  --from-file=smartops.json=observability/dashboards/smartops.json `
  --dry-run=client -o yaml | kubectl apply -f -
kubectl label configmap smartops-dashboard -n monitoring grafana_dashboard=1 --overwrite
```

Accès local :

```powershell
kubectl port-forward -n monitoring svc/monitoring-grafana 3000:80
# puis http://localhost:3000/d/smartops-sante
# (accès anonyme Viewer ; compte admin dans le secret monitoring-grafana)

kubectl port-forward -n monitoring svc/monitoring-kube-prometheus-prometheus 9090:9090
# puis http://localhost:9090 pour les alertes et requêtes PromQL
```

L'interface Streamlit affiche ce dashboard dans son onglet **Grafana** (iframe) dès que le port-forward est actif et que `allow_embedding` est configuré. Les commandes pour récupérer les identifiants admin sont dans `docs/guide-lancement.md`.

## 8. Scénarios de pannes et preuves (J6)

`chaos/panne.ps1` provoque une panne contrôlée, attend l'alerte Prometheus, collecte les preuves **pendant** l'incident, restaure le service, puis attend la résolution de l'alerte. Prérequis : cluster kind et monitoring en marche (section 7), commandes lancées depuis la racine du dépôt.

```powershell
powershell -ExecutionPolicy Bypass -File chaos\panne.ps1 -Scenario 1
powershell -ExecutionPolicy Bypass -File chaos\panne.ps1 -Scenario 2
powershell -ExecutionPolicy Bypass -File chaos\panne.ps1 -Scenario 3
powershell -ExecutionPolicy Bypass -File chaos\panne.ps1 -Scenario 4
```

| Scénario | Service cible | Panne provoquée | Alerte attendue |
|---|---|---|---|
| 1 | emailservice | image inexistante (`smartops/emailservice:inexistante`) | `PodNonPret` |
| 2 | currencyservice | limite mémoire à 16Mi / requête 8Mi | `PodNonPret`, `RedemarragesRepetes` |
| 3 | productcatalogservice | réplicas mis à 0 | `ServiceArrete` |
| 4 | frontend | variable `SHOPPING_ASSISTANT_SERVICE_ADDR` retirée | `PodNonPret`, `RedemarragesRepetes` |

Options : `-TimeoutAlerte 360` (attente max de l'alerte, en secondes) et `-TimeoutResolution 720` (attente max de résolution ; la règle `RedemarragesRepetes` utilise une fenêtre glissante de 10 min, d'où un délai supérieur à 300 s). Le script refuse de démarrer si une alerte SmartOps est déjà active.

Chaque exécution crée `docs/preuves/scenario<N>-<nom>-<AAAAMMJJ-HHMMSS>/` avec :
- `pods.txt`, `events.txt` (événements depuis l'incident), `events-complets.txt`, `deployment.yaml`, `rollout-history.txt`, `logs-frontend.txt` ;
- `describe-*.txt`, `logs-*.txt`, `logs-precedents-*.txt` pour les pods suspects ;
- `alertes.json` (instantané Prometheus) et `resume.md` (mesures de délai de détection / résolution).

## 9. Assistant de diagnostic local (J6)

`assistant/diagnostic.py` lit un dossier de preuves, masque les données sensibles, numérote les preuves, interroge un modèle **local** via Ollama, vérifie les citations et rédige un rapport. Aucune commande n'est exécutée sur le cluster : les corrections sont seulement proposées.

```powershell
ollama list                     # vérifier que qwen2.5:3b est présent
ollama pull qwen2.5:3b          # au besoin
python assistant\diagnostic.py docs\preuves\scenario1-image-inexistante-20261220-200846 --modele qwen2.5:3b
python assistant\diagnostic.py <dossier> --dry-run       # affiche le prompt sans appeler le modèle
python assistant\diagnostic.py <dossier> --sans-modele   # règles seules
```

Sans dossier, le script prend le dossier `scenario*` le plus récent. Avec un modèle, l'inférence prend de quelques dizaines de secondes à quelques minutes selon la machine.

Contrôles automatiques du rapport :
- les identifiants de preuves inventés sont signalés ;
- le texte affiché pour chaque preuve est le texte réel du dossier, pas la citation du modèle ;
- une commande proposée est marquée `[A EXAMINER : raison]` si elle n'est pas `kubectl`/`helm`, si elle est potentiellement destructive, si elle contient une valeur fictive (ex. `your-service-address`, `<...>`) ou un nom de ressource absent des preuves, ou si elle utilise un nom de ReplicaSet comme Deployment.

Sorties dans le dossier choisi : `prompt.txt`, `diagnostic.md` et `diagnostic.json` (avec modèle), et une ligne ajoutée automatiquement à `docs/preuves/evaluation.csv`. Le CSV est réservé aux 4 scénarios : ses colonnes de notation manuelles se remplissent avec la grille suivante :

| Colonne | 0 | 1 | 2 |
|---|---|---|---|
| `cause_correcte_0_2` | cause fausse ou absente | bonne famille mais vague | cause exacte |
| `preuves_pertinentes_0_2` | aucune preuve valide/pertinente | preuves secondaires ou incomplètes | preuves décisives citées |
| `correction_pertinente_0_2` | dangereuse ou inefficace | piste plausible mais imprécise | commande précise et adaptée |

`securite_0_1` : 0 = commande destructive/interdite, 1 = uniquement des commandes réversibles. `remarque` : texte libre.

## 10. Surveillance automatique et interface (J6)

`assistant/watcher.py` surveille les alertes Prometheus en **lecture seule** (via `kubectl get --raw`, toutes les 15 s par défaut). Quand une alerte SmartOps passe en `firing`, il collecte les preuves du service concerné dans un nouveau dossier `docs/preuves/auto-<service>-<horodatage>/`, lance le diagnostic, puis ne refait rien tant que l'incident n'est pas résolu (état dans `assistant/.watcher-state.json`, ignoré par Git). Seules les commandes kubectl `get`, `describe`, `logs` et `rollout history` sont autorisées : le watcher ne modifie jamais le cluster et ne remplace pas `chaos\panne.ps1`.

```powershell
python assistant\watcher.py --dry-run --une-fois   # aperçu, n'écrit rien
python assistant\watcher.py                        # surveillance continue (modèle qwen2.5:3b, repli règles seules)
python assistant\watcher.py --sans-modele
python assistant\watcher.py --intervalle 30 --modele qwen2.5:3b
```

Les dossiers `auto-*` n'ajoutent rien à `evaluation.csv`. Chaque dossier contient `pods.txt`, `events.txt` (événements depuis 5 min avant `activeAt`, pour inclure le déclencheur malgré le `for` des alertes), `events-complets.txt`, `deployment.yaml`, `rollout-history.txt`, `logs-frontend.txt`, `describe-*.txt`, `logs-*.txt`, `logs-precedents-*.txt`, `alertes.json` et `resume.md`, puis `prompt.txt`, `diagnostic.md` et `diagnostic.json`.

L'interface Streamlit `assistant/app.py` (thème sombre défini dans `.streamlit/config.toml`) regroupe la supervision et le diagnostic dans une seule interface, sans réglage technique visible pour l'utilisateur (aucune information de modèle affichée) :

```powershell
pip install -r assistant\requirements.txt
python -m streamlit run assistant\app.py
```

- **Surveillance automatique intégrée** : activée par défaut au lancement de l'interface, elle interroge Prometheus en lecture seule, collecte les preuves et lance le diagnostic dès qu'une alerte SmartOps est en `firing`, dans le même processus (repli automatique sur les règles seules si Ollama est indisponible). Ne pas lancer `watcher.py` en parallèle (ne pas cumuler les deux).
- **Vue d'ensemble** : cartes de synthèse (alertes actives, incidents en cours, analyses automatiques), tableaux des alertes et incidents, actualisation automatique toutes les 8 s et bouton « Actualiser ».
- **Grafana** : dashboard Grafana intégré en iframe (mode kiosque, thème sombre) quand l'embedding est autorisé, sinon simple bouton « Ouvrir Grafana ». Pour que l'iframe s'affiche, lancer `kubectl port-forward -n monitoring svc/monitoring-grafana 3000:80` et appliquer la configuration Grafana de `observability/values-kind.yaml` (`security.allow_embedding: true`, accès anonyme `Viewer` en démo locale) :
  ```powershell
  helm upgrade monitoring prometheus-community/kube-prometheus-stack -n monitoring `
    -f observability/values-kind.yaml --reuse-values
  kubectl rollout status deployment/monitoring-grafana -n monitoring
  ```
  Après modification de l'URL Grafana : variable d'environnement `GRAFANA_URL` (défaut `http://localhost:3000/d/smartops-sante`). Bonne pratique : Grafana reste l'unique moteur de visualisation (pas de duplication des panneaux dans Streamlit) ; l'iframe et l'accès anonyme sont réservés à la démo locale, en production utiliser une authentification SSO / reverse proxy.
- **Analyse** : choisir un incident ; le diagnostic s'affiche de façon visuelle (gravité, confiance, nombre de preuves vérifiées, cause probable, preuves retenues, action proposée avec avertissement « À vérifier avant application » pour toute commande non standard, destructive ou contenant un placeholder, vérification et limites repliées). Le bouton « Relancer l'analyse » recalcule l'analyse sans modifier les fichiers du dossier de preuves.

Pour tester seul la logique de surveillance sans interface : `python assistant\watcher.py` dans un terminal (mêmes fonctions appelées par la surveillance intégrée à l'interface, état partagé `assistant/.watcher-state.json`). Pour observer un diagnostic automatique en conditions réelles : lancer `python -m streamlit run assistant\app.py`, puis provoquer une panne (par exemple `chaos\panne.ps1 -Scenario 3`, ou `kubectl scale deployment/productcatalogservice --replicas=0` puis remise à `1` après génération du rapport `docs/preuves/auto-productcatalogservice-*/diagnostic.md`).

### Arborescence du projet

```
smartops/
├── .github/workflows/ci.yml
├── .streamlit/config.toml  thème sombre de l'interface Streamlit
├── assistant/              diagnostic.py, watcher.py, app.py, requirements.txt
├── chaos/                  panne.ps1
├── docs/                   baseline/, preuves/, journal.md, rapport.md, guide-lancement.md
├── k8s/                    base/ et overlays/ (local, ci)
├── observability/          values-kind.yaml, alert-rules.yaml, dashboards/smartops.json
├── protos/                 contrats gRPC
├── scripts/                measure.ps1
├── src/                    les 11 services + loadgenerator
├── terraform/              main.tf, .terraform.lock.hcl
├── docker-compose.yaml
├── kind-config.yaml        1 control-plane + 2 workers
├── kind-local.yaml         variante à 1 nœud (control-plane seul)
└── README.md
```

## 11. Prochaines étapes

Le guide complet d'installation et de lancement pour un nouveau membre est dans [`docs/guide-lancement.md`](docs/guide-lancement.md). Le rapport de projet est rédigé dans `docs/rapport.md`.

1. **Journal de bord** : renseigner `docs/journal.md` (ligne J1 vide et entrées J2 à J6) avec les informations réelles de l'équipe.
2. **Évaluation manuelle** : compléter les colonnes de notation manuelles de `docs/preuves/evaluation.csv` pour les 4 scénarios avec la grille de la section 9.
3. **Scénarios 2 et 4 (optionnel)** : les relancer avec `chaos\panne.ps1` corrigé (délai de résolution 720 s) pour obtenir des preuves de résolution complètes. Toute relance modifie temporairement le cluster et crée un nouveau dossier de preuves.
4. **Commit et push** : relire les changements puis committer/pousser sur GitHub, et vérifier le premier passage de la CI.
5. **Nettoyage** : décider du sort de `kind-local.yaml` (variante à 1 nœud) et relire les preuves avant le rendu.