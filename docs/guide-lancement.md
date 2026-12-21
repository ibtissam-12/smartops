# Guide de lancement - SmartOps

Ce guide permet à un nouveau membre de l'équipe d'installer, lancer et vérifier SmartOps depuis un poste Windows (PowerShell), ou de relancer une installation déjà prête.

> Toutes les commandes se lancent depuis la racine du dépôt.

## 0. Vue d'ensemble

SmartOps fait tourner la boutique **Online Boutique** sur un cluster Kubernetes local **kind**, avec :

- la boutique dans le namespace `default` (frontend, services gRPC, redis) ;
- la supervision dans le namespace `monitoring` (Prometheus, Alertmanager, Grafana) ;
- l'assistant de diagnostic local dans `assistant/` (Ollama + Streamlit) ;
- les scénarios de pannes dans `chaos/panne.ps1`.

Ports utilisés :

| Port local | Service | Accès |
|---|---|---|
| `8080` | Boutique (frontend) | `kubectl port-forward -n default svc/frontend 8080:80` |
| `8501` | Interface Streamlit | `python -m streamlit run assistant\app.py` |
| `3000` | Grafana | `kubectl port-forward -n monitoring svc/monitoring-grafana 3000:80` |
| `9090` | Prometheus (optionnel) | `kubectl port-forward -n monitoring svc/monitoring-kube-prometheus-prometheus 9090:9090` |
| `11434` | Ollama (local) | lancé par l'application Ollama |

---

## 1. Prérequis

- Windows 10/11, PowerShell, **Docker Desktop** démarré (moteur Linux).
- Dépôt récupéré (voir section 2).
- Outils installés :

```powershell
winget install -e --id Docker.DockerDesktop
winget install -e --id Git.Git
winget install -e --id Python.Python.3.12
winget install -e --id Kubernetes.kubectl
winget install -e --id Kubernetes.kind
winget install -e --id Helm.Helm
winget install -e --id Hashicorp.Terraform
winget install -e --id Ollama.Ollama
```

Rouvrir le terminal après les installations, démarrer Docker Desktop et vérifier :

```powershell
docker version
kubectl version --client
kind version
helm version
python --version
ollama --version
```

`terraform version` est utile seulement si tu crées le cluster avec Terraform (voir README section 6).

---

## 2. Récupérer le projet

```powershell
git clone https://github.com/ibtissam-12/smartops.git
cd smartops
```

Si le dépôt distant n'a pas encore reçu les derniers travaux (assistant, chaos, documentation), utiliser le dossier de travail transmis par l'équipe ou attendre le push final.

---

## 3. Installation complète (première fois)

### 3.1 Tester la boutique avec Docker Compose (optionnel)

```powershell
$env:COMPOSE_PARALLEL_LIMIT = 2
docker compose up -d --build
```

Ouvrir `http://localhost:8080`, vérifier que la boutique s'affiche, puis arrêter :

```powershell
docker compose down
```

Faire `docker compose down` avant de libérer le port `8080` pour Kubernetes.

### 3.2 Créer le cluster kind

```powershell
kind create cluster --name smartops --config kind-config.yaml
kubectl get nodes
```

Attendu : 3 nœuds `Ready` (1 control-plane + 2 workers).

Alternative avec Terraform : suivre le README section 6 (`terraform init`, `plan`, `apply`). Ne pas cumuler les deux méthodes sur le même cluster.

Pour vérifier si un cluster existe déjà :

```powershell
kind get clusters
kubectl get nodes
```

### 3.3 Construire et charger les images

```powershell
$env:COMPOSE_PARALLEL_LIMIT = 2
docker compose build

$services = "frontend","productcatalogservice","currencyservice","cartservice","recommendationservice","shippingservice","paymentservice","emailservice","checkoutservice","adservice"
foreach ($s in $services) { kind load docker-image "smartops/${s}:dev" --name smartops }
```

### 3.4 Déployer la boutique

```powershell
kubectl apply -k k8s/overlays/local
kubectl wait --for=condition=Available deployment --all -n default --timeout=300s
kubectl get pods -n default
```

Attendu : tous les déploiements disponibles (`frontend` 2/2, les autres 1/1).

### 3.5 Installer le monitoring

```powershell
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm upgrade --install monitoring prometheus-community/kube-prometheus-stack `
  -n monitoring --create-namespace -f observability/values-kind.yaml
```

Attendre que les pods du namespace `monitoring` soient `Running` et prêts (Prometheus, Alertmanager, Grafana, operator, sidecars) :

```powershell
kubectl get pods -n monitoring
```

`observability/values-kind.yaml` allège le chart pour kind et configure déjà Grafana pour l'iframe Streamlit (`security.allow_embedding: true`, accès anonyme `Viewer` en démo locale uniquement).

Sur une installation **déjà existante** où ces réglages Grafana manquent :

```powershell
helm upgrade monitoring prometheus-community/kube-prometheus-stack `
  -n monitoring -f observability/values-kind.yaml --reuse-values
kubectl rollout status deployment/monitoring-grafana -n monitoring
```

Si `helm` est bloqué par une politique locale, voir l'annexe A.

### 3.6 Règles d'alerte et dashboard Grafana

```powershell
kubectl apply -f observability/alert-rules.yaml

kubectl create configmap smartops-dashboard -n monitoring `
  --from-file=smartops.json=observability/dashboards/smartops.json `
  --dry-run=client -o yaml | kubectl apply -f -
kubectl label configmap smartops-dashboard -n monitoring grafana_dashboard=1 --overwrite
```

Attendu : 6 règles SmartOps (`PodNonPret`, `DeploymentIndisponible`, `ServiceArrete`, `RedemarragesRepetes`, `MemoireProcheLimite`, `CurrencyServiceMemoireElevee`) et le dashboard `smartops-sante` chargé par le sidecar Grafana.

### 3.7 Ollama

Lancer Ollama (application ou service local), puis :

```powershell
ollama pull qwen2.5:3b
ollama list
```

Le diagnostic utilise `qwen2.5:3b`. Si Ollama est indisponible, l'assistant bascule automatiquement sur les règles seules.

### 3.8 Interface Streamlit

Dans un terminal dédié :

```powershell
python -m pip install -r assistant\requirements.txt
python -m streamlit run assistant\app.py
```

Ouvrir `http://localhost:8501` et garder le terminal ouvert. La surveillance automatique démarre avec l'interface (lecture seule).

Si le port `8501` est occupé : `python -m streamlit run assistant\app.py --server.port 8502`.

### 3.9 Grafana dans un autre terminal

```powershell
kubectl port-forward -n monitoring svc/monitoring-grafana 3000:80
```

Garder ce terminal ouvert. Dans Streamlit, l'onglet **Grafana** affiche alors le dashboard dans l'iframe (mode kiosque sombre). Accès direct : `http://localhost:3000/d/smartops-sante`.

L'accès anonyme est en lecture (`Viewer`). Pour modifier les dashboards, le compte admin se trouve dans le secret Kubernetes `monitoring-grafana` :

```powershell
$s = kubectl -n monitoring get secret monitoring-grafana -o json | ConvertFrom-Json
"utilisateur : " + [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($s.data.'admin-user'))
"mot de passe : " + [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($s.data.'admin-password'))
```

---

## 4. Relancer au quotidien (installation déjà prête)

1. Démarrer **Docker Desktop** et **Ollama**.
2. Vérifier le cluster :

```powershell
kubectl get nodes
```

Si l'API ne répond pas, vérifier que les conteneurs kind tournent et les redémarrer si besoin :

```powershell
docker ps -a --filter "name=smartops"
docker start smartops-control-plane
# Si le cluster a été créé avec kind-config.yaml (3 nœuds), ajouter :
# docker start smartops-worker smartops-worker2
```

3. Terminal A - accès Grafana :

```powershell
kubectl port-forward -n monitoring svc/monitoring-grafana 3000:80
```

4. Terminal B - interface :

```powershell
python -m streamlit run assistant\app.py
```

Ouvrir `http://localhost:8501` (rafraîchir avec `F5`).

---

## 5. Vérifier que tout fonctionne

```powershell
kubectl get nodes
kubectl get pods -n default
kubectl get pods -n monitoring
python assistant\watcher.py --dry-run --une-fois
```

Attendu :

- nœuds `Ready`, pods applicatifs et monitoring prêts ;
- `aucune alerte SmartOps en firing` (commande en lecture seule, sans écriture) ;
- dans Streamlit : badge `Surveillance active`, `0` alerte active, onglet **Grafana** avec le dashboard visible ;
- dans l'onglet **Analyse** : la liste des incidents s'affiche avec le diagnostic visuel.

---

## 6. Tester un parcours de bout en bout

Voir aussi le README pour le détail des scénarios et de l'évaluation.

### 6.1 Parcours client de la boutique

**Terminal** :

```powershell
kubectl port-forward -n default svc/frontend 8080:80
```

Ouvrir `http://localhost:8080`, choisir un produit, l'ajouter au panier, aller dans le panier et valider la commande avec les données de test :

- e-mail : `test@example.com`
- adresse : `Rue1`, code postal `20000`, ville `Casablanca`, état `CS`, pays `Maroc`
- carte : `4432801561520454`, expiration `1/2030`, CVV `672`

Résultat attendu : `Your order is complete`.

Version automatisée (même parcours que la CI) :

```powershell
$jar = Join-Path $env:TEMP "smartops-jar.txt"

curl.exe -fsS -c $jar -b $jar http://localhost:8080 -o NUL

curl.exe -fsS -c $jar -b $jar `
  -d "product_id=OLJCESPC7Z" -d "quantity=1" `
  http://localhost:8080/cart -o NUL

$r = curl.exe -fsS -c $jar -b $jar `
  http://localhost:8080/cart/checkout `
  -d "email=test@example.com" `
  -d "street_address=Rue1" -d "zip_code=20000" `
  -d "city=Casablanca" -d "state=CS" -d "country=Maroc" `
  -d "credit_card_number=4432801561520454" `
  -d "credit_card_expiration_month=1" `
  -d "credit_card_expiration_year=2030" `
  -d "credit_card_cvv=672" | Out-String

if ($r -match "Your order is complete") { "Commande OK" } else { "Commande NON confirmee" }
```

### 6.2 Parcours incident complet (modifie temporairement le cluster)

> Ce test crée de nouvelles preuves dans `docs/preuves/`. Les preuves existantes ne sont pas modifiées. Ne pas lancer `python assistant\watcher.py` sans `--dry-run` en parallèle de l'interface.

Garder Streamlit ouvert (surveillance active), puis dans un autre terminal :

```powershell
powershell -ExecutionPolicy Bypass -File chaos\panne.ps1 -Scenario 3
```

Le script met `productcatalogservice` à 0 réplica, attend l'alerte, collecte les preuves dans `docs/preuves/scenario3-*`, remet le service à 1 réplica et attend la résolution (jusqu'à 720 s). En parallèle, la surveillance intégrée détecte l'alerte, crée un dossier `docs/preuves/auto-productcatalogservice-*` et lance le diagnostic.

À vérifier :

- **Vue d'ensemble** : alerte active, incident `productcatalogservice` (`Analyse en cours` puis `Analysé`), puis retour à 0 incident ;
- **Analyse** : choisir le nouvel incident, vérifier les cartes (gravité, confiance, preuves, cause, action proposée) ;
- le dossier `auto-*` contient `diagnostic.md` et `diagnostic.json` ;
- `docs/preuves/evaluation.csv` reste à 5 lignes (en-tête + 4 scénarios) :

```powershell
(Get-Content docs\preuves\evaluation.csv).Count
```

---

## 7. Dépannage

| Problème | Piste |
|---|---|
| `The connection to the server localhost:... was refused` | Docker Desktop est arrêté ou le conteneur kind est arrêté : démarrer Docker Desktop / `docker start smartops-control-plane`. |
| `kind` ou `helm` non reconnu | Fermer et rouvrir le terminal après `winget` ; vérifier le `PATH` (README section 3). |
| Port `8080`, `3000` ou `8501` déjà utilisé | Arrêter l'ancien processus ou choisir un autre port local (ex. `18080:80`, `3001:80`, `--server.port 8502`). |
| Onglet Grafana : `Grafana ne répond pas.` | Le port-forward `3000:80` n'est pas lancé ; relancer la commande de la section 3.9. |
| Onglet Grafana : `Grafana s'ouvre dans un nouvel onglet.` | L'embedding n'est pas actif : appliquer la configuration `values-kind.yaml` (section 3.5) ou l'annexe A, puis redémarrer Grafana. |
| Streamlit affiche `Alertes momentanément indisponibles.` | Le cluster ou kubectl n'est pas joignable : vérifier `kubectl get nodes`. |
| Aucun diagnostic automatique après une panne | Vérifier que Streamlit est ouvert (badge `Surveillance active`), que l'alerte est `firing` (délai `for` de 1 à 2 min) et attendre le cycle de 15 s. Si Ollama n'est pas lancé, le diagnostic bascule sur les règles seules. |
| Diagnostic très lent | L'inférence locale prend de quelques dizaines de secondes à quelques minutes selon la machine ; ne pas fermer Streamlit. |
| Helm bloqué (AppLocker) | Voir annexe A pour la configuration Grafana ; pour l'installation complète du chart, utiliser un poste où Helm s'exécute. |

---

## 8. Annexes

### A. Configurer Grafana sans Helm (si `helm` est bloqué)

Concerne le réglage de l'iframe. La référence reste `observability/values-kind.yaml`.

1. Vérifier le contenu actuel :

```powershell
kubectl -n monitoring get configmap monitoring-grafana -o jsonpath="{.data.grafana\.ini}"
```

2. Si les sections manquent, éditer la ConfigMap :

```powershell
kubectl -n monitoring edit configmap monitoring-grafana
```

Ajouter à la fin de la valeur `grafana.ini` (même indentation YAML que les lignes existantes) :

```ini
[security]
allow_embedding = true
[auth.anonymous]
enabled = true
org_role = Viewer
[auth]
disable_login_form = false
```

3. Redémarrer Grafana :

```powershell
kubectl rollout restart deployment/monitoring-grafana -n monitoring
kubectl rollout status deployment/monitoring-grafana -n monitoring
```

Sur le cluster local actuel, ce réglage est déjà appliqué.

### B. Règles du projet à respecter

- `chaos/panne.ps1` et les dossiers `docs/preuves/` existants ne se modifient pas sans accord de l'équipe.
- `docs/preuves/evaluation.csv` est réservé aux 4 scénarios `scenario*` ; les dossiers `auto-*` ne doivent jamais y ajouter de ligne. Les colonnes de notation manuelles se remplissent à la main (grille README section 9).
- `docs/journal.md` se remplit avec les informations réelles de l'équipe (ne rien inventer).
- L'assistant ne fait que proposer des commandes : aucune n'est exécutée automatiquement ; toute commande marquée `[A EXAMINER]` doit être vérifiée avant usage.
- La surveillance intégrée à Streamlit et `watcher.py` ne lisent le cluster qu'avec des commandes kubectl autorisées en lecture seule. Ne pas lancer les deux surveillances à la fois.
- L'accès anonyme Grafana `Viewer` est réservé à la démo locale ; en production, utiliser SSO / reverse proxy.

### C. Fichiers encore à compléter par l'équipe

- `docs/journal.md` : ligne J1 vide et entrées J2 à J6 à renseigner.
- `docs/preuves/evaluation.csv` : colonnes manuelles des 4 scénarios à noter.
- Optionnel : relancer les scénarios 2 et 4 avec `chaos\panne.ps1` corrigé (délai 720 s) pour des preuves de résolution complètes.
