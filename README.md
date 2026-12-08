# SmartOps : partie Kubernetes (J4)

Déploiement local de la boutique Online Boutique sur un cluster kind.
Environnement : Windows, PowerShell, Docker Desktop.

## 1. Ce qui a été fait

- Installation de `kubectl` et `kind`.
- Création d'un cluster : 1 control-plane et 2 workers (`kind-config.yaml`).
- Manifestes des 10 services et de `redis-cart` (un `Deployment` et un `Service` chacun).
- Images construites en local puis chargées dans le cluster.
- Répliques : `frontend` 3, `productcatalogservice` 2, `currencyservice` 2, les autres 1.

**À vérifier :** tous les pods en `1/1` et une commande complète dans la boutique.

## 2. Structure

```
smartops/
├── kind-config.yaml
├── k8s/
│   ├── README.md
│   ├── frontend.yaml
│   ├── productcatalogservice.yaml
│   ├── currencyservice.yaml
│   ├── cartservice.yaml
│   ├── redis-cart.yaml
│   ├── recommendationservice.yaml
│   ├── shippingservice.yaml
│   ├── paymentservice.yaml
│   ├── emailservice.yaml
│   ├── checkoutservice.yaml
│   └── adservice.yaml
└── .github/workflows/ci.yml   (CI existante)
```

Toutes les commandes se lancent à la racine `smartops/`.

## 3. Lancer avec Docker Compose (sans Kubernetes)

```powershell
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

# Arrêter (à faire avant d'utiliser le port 8080 avec Kubernetes)
docker compose down
```

## 4. Installer les outils Kubernetes

```powershell
winget install -e --id Kubernetes.kubectl
winget install -e --id Kubernetes.kind
```

Rouvrir le terminal, puis vérifier :

```powershell
docker version
kubectl version --client
kind version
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

## 5. Déployer sur Kubernetes

Créer le cluster (`kind-config.yaml` définit les 3 nœuds) :

```powershell
kind create cluster --name smartops --config kind-config.yaml
kubectl get nodes
```

Pour repartir de zéro : `kind delete cluster --name smartops`.

Construire les images et les charger dans le cluster :

```powershell
docker compose build
$services = "frontend","productcatalogservice","currencyservice","cartservice","recommendationservice","shippingservice","paymentservice","emailservice","checkoutservice","adservice"
foreach ($s in $services) { kind load docker-image "smartops/${s}:dev" --name smartops }
```

Déployer et vérifier :

```powershell
kubectl apply -f k8s/
kubectl get pods -o wide
kubectl get services
```

Ouvrir la boutique (laisser la commande tourner) :

```powershell
kubectl port-forward service/frontend 8080:80
```

## 6. Expérimenter

```powershell
# Supprimer un pod : Kubernetes en recrée un
kubectl get pods
kubectl delete pod NOM_DU_POD      # remplacer par un vrai nom
kubectl get pods -o wide

# Changer le nombre de répliques
kubectl scale deployment frontend --replicas=5
kubectl get pods -o wide
kubectl scale deployment frontend --replicas=3

# Lire les logs
kubectl logs deployment/checkoutservice

# Redémarrer progressivement
kubectl rollout restart deployment/frontend
kubectl rollout status deployment/frontend
```

En cas de problème : `kubectl describe pod NOM_DU_POD`.

## 7. Prochaines étapes

1. Regrouper les manifestes avec Kustomize (`k8s/kustomization.yaml`, puis `kubectl apply -k k8s/`).
2. Utiliser les images GHCR publiées par la CI.
3. Ajouter le déploiement (CD) dans `.github/workflows/ci.yml` : cluster temporaire, déploiement, test.
4. Décrire l'infrastructure avec Terraform (`terraform/`).
5. Ouvrir une pull request vers `devops`, compléter `docs/journal.md` et ajouter des captures.
