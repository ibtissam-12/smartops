# SmartOps - J6 : scenarios de pannes avec collecte automatique des preuves
# Usage (a la racine du depot, cluster et monitoring en marche) :
#   powershell -ExecutionPolicy Bypass -File chaos\panne.ps1 -Scenario 1
#
# Scenarios :
#   1 image inexistante        (emailservice)           -> ErrImagePull / ImagePullBackOff
#   2 memoire insuffisante     (currencyservice)        -> OOMKilled, code 137
#   3 service arrete           (productcatalogservice)  -> 0 replica disponible
#   4 configuration incorrecte (frontend)               -> CrashLoopBackOff, code 1
#
# Le script : provoque la panne, attend l'alerte, collecte les preuves, restaure, attend la resolution.

param(
    [Parameter(Mandatory = $true)][ValidateSet(1, 2, 3, 4)][int]$Scenario,
    [int]$TimeoutAlerte = 360,
    # > fenetre de 10 min de la regle RedemarragesRepetes (increase[10m])
    [int]$TimeoutResolution = 720
)
$ErrorActionPreference = "Continue"

$scenarios = @{
    1 = @{ nom = "image-inexistante";         cible = "emailservice";          attendu = @("PodNonPret") }
    2 = @{ nom = "memoire-insuffisante";      cible = "currencyservice";       attendu = @("PodNonPret", "RedemarragesRepetes") }
    3 = @{ nom = "service-arrete";            cible = "productcatalogservice"; attendu = @("ServiceArrete", "DeploymentIndisponible") }
    4 = @{ nom = "configuration-incorrecte";  cible = "frontend";              attendu = @("PodNonPret", "RedemarragesRepetes") }
}
$s = $scenarios[$Scenario]
$cible = $s.cible

function Get-AlertesActives {
    # Interroge Prometheus par le proxy de l'API Kubernetes (pas de port-forward necessaire)
    $raw = kubectl get --raw "/api/v1/namespaces/monitoring/services/monitoring-kube-prometheus-prometheus:9090/proxy/api/v1/alerts" 2>$null
    if (-not $raw) { return @() }
    try { $j = $raw | ConvertFrom-Json } catch { return @() }
    return @($j.data.alerts | Where-Object { $_.labels.alertname -ne "Watchdog" -and $_.labels.alertname -ne "InfoInhibitor" })
}

function Provoquer {
    switch ($Scenario) {
        1 { kubectl set image deployment/emailservice '*=smartops/emailservice:inexistante' }
        2 { kubectl set resources deployment/currencyservice --requests=memory=8Mi --limits=memory=16Mi }
        3 { kubectl scale deployment/productcatalogservice --replicas=0 }
        4 { kubectl set env deployment/frontend SHOPPING_ASSISTANT_SERVICE_ADDR- }
    }
}

function Restaurer {
    if ($Scenario -eq 3) {
        kubectl scale deployment/productcatalogservice --replicas=1
    } else {
        kubectl rollout undo deployment/$cible
    }
    kubectl rollout status deployment/$cible --timeout=180s
}

function Get-EvenementsRecents($depuis) {
    # Evenements du cluster depuis le debut de l'incident (evite de melanger les scenarios precedents)
    $debut = $depuis.ToUniversalTime().AddSeconds(-30)
    $inv = [Globalization.CultureInfo]::InvariantCulture
    $styles = [Globalization.DateTimeStyles]::AdjustToUniversal -bor [Globalization.DateTimeStyles]::AssumeUniversal
    $json = kubectl get events -o json | ConvertFrom-Json
    $lignes = @()
    foreach ($e in $json.items) {
        $ts = $e.lastTimestamp
        if (-not $ts) { $ts = $e.eventTime }
        if (-not $ts) { $ts = $e.metadata.creationTimestamp }
        if ($ts -is [datetime]) { $d = $ts.ToUniversalTime() } else { $d = [datetime]::Parse("$ts", $inv, $styles) }
        if ($d -ge $debut) {
            $msg = ($e.message -replace "\s+", " ")
            $objet = $e.involvedObject.kind.ToLower() + "/" + $e.involvedObject.name
            $texte = "{0} {1} {2} {3} {4}" -f $d.ToLocalTime().ToString("HH:mm:ss"), $e.type, $e.reason, $objet, $msg
            $lignes += [pscustomobject]@{ Quand = $d; Texte = $texte }
        }
    }
    "HEURE TYPE REASON OBJET MESSAGE"
    $lignes | Sort-Object Quand | ForEach-Object { $_.Texte }
}

function Collecter($dossier, $depuis) {
    New-Item -ItemType Directory -Force $dossier | Out-Null
    kubectl get pods -o wide                      | Out-File -Encoding utf8 "$dossier\pods.txt"
    kubectl get events --sort-by=.lastTimestamp   | Out-File -Encoding utf8 "$dossier\events-complets.txt"
    Get-EvenementsRecents $depuis                 | Out-File -Encoding utf8 "$dossier\events.txt"
    kubectl get deployment $cible -o yaml         | Out-File -Encoding utf8 "$dossier\deployment.yaml"
    kubectl rollout history deployment/$cible     | Out-File -Encoding utf8 "$dossier\rollout-history.txt"
    kubectl logs deployment/frontend --tail=60 2>&1 | ForEach-Object { "$_" } | Out-File -Encoding utf8 "$dossier\logs-frontend.txt"

    # Pods suspects (non prets) de la cible ; a defaut, tous les pods de la cible
    $liste = kubectl get pods -l app=$cible -o json | ConvertFrom-Json
    $suspects = @()
    foreach ($pod in $liste.items) {
        $pret = $true
        foreach ($c in $pod.status.containerStatuses) { if (-not $c.ready) { $pret = $false } }
        if ((-not $pret) -or ($pod.status.phase -ne "Running")) { $suspects += $pod }
    }
    if ($suspects.Count -eq 0) { $suspects = @($liste.items) }
    foreach ($pod in $suspects) {
        $n = $pod.metadata.name
        kubectl describe pod $n                                              | Out-File -Encoding utf8 "$dossier\describe-$n.txt"
        kubectl logs $n --tail=80 2>&1 | ForEach-Object { "$_" }            | Out-File -Encoding utf8 "$dossier\logs-$n.txt"
        kubectl logs $n --previous --tail=80 2>&1 | ForEach-Object { "$_" }  | Out-File -Encoding utf8 "$dossier\logs-precedents-$n.txt"
    }
    Get-AlertesActives | ConvertTo-Json -Depth 6   | Out-File -Encoding utf8 "$dossier\alertes.json"
}

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$dossier = "docs\preuves\scenario$Scenario-$($s.nom)-$stamp"
Write-Host "== Scenario $Scenario : $($s.nom) (cible : $cible) ==" -ForegroundColor Cyan

# Etat de depart : aucune alerte SmartOps (meme d'un scenario precedent) ne doit etre active
$alertesSmartops = @("PodNonPret", "DeploymentIndisponible", "ServiceArrete", "RedemarragesRepetes",
                     "MemoireProcheLimite", "CurrencyServiceMemoireElevee")
$avant = Get-AlertesActives | Where-Object { $alertesSmartops -contains $_.labels.alertname }
if ($avant) {
    $noms = ($avant | ForEach-Object { "$($_.labels.alertname) ($($_.state))" } | Sort-Object -Unique) -join ", "
    Write-Host "Des alertes SmartOps sont deja actives : $noms. Remets le cluster en etat avant de commencer." -ForegroundColor Red
    exit 1
}

# 1. Panne
$t0 = Get-Date
Write-Host "[$($t0.ToString('HH:mm:ss'))] Panne provoquee"
Provoquer

# 2. Attente de l'alerte
Write-Host "Attente de l'alerte (max $TimeoutAlerte s) ..."
$detecte = $null
$alerteNom = ""
while (((Get-Date) - $t0).TotalSeconds -lt $TimeoutAlerte) {
    Start-Sleep -Seconds 15
    $al = Get-AlertesActives | Where-Object { $s.attendu -contains $_.labels.alertname -and $_.state -eq "firing" }
    if ($al) { $detecte = Get-Date; $alerteNom = ($al | Select-Object -First 1).labels.alertname; break }
}
if ($detecte) {
    $delai = [int]($detecte - $t0).TotalSeconds
    Write-Host "[$($detecte.ToString('HH:mm:ss'))] Alerte $alerteNom en FIRING apres $delai s" -ForegroundColor Green
} else {
    Write-Host "Aucune alerte attendue en firing dans le delai : a noter comme limite de la supervision." -ForegroundColor Yellow
}

# 3. Preuves (collectees PENDANT l'incident)
Write-Host "Collecte des preuves dans $dossier"
Collecter $dossier $t0

# 4. Restauration
$tRestaure = Get-Date
Write-Host "[$($tRestaure.ToString('HH:mm:ss'))] Restauration"
Restaurer

# 5. Attente de la resolution
$resolu = $null
while (((Get-Date) - $tRestaure).TotalSeconds -lt $TimeoutResolution) {
    Start-Sleep -Seconds 15
    $encore = Get-AlertesActives | Where-Object { $s.attendu -contains $_.labels.alertname }
    if (-not $encore) { $resolu = Get-Date; break }
}

# 6. Resume
$lignes = @()
$lignes += "# Scenario $Scenario : $($s.nom)"
$lignes += ""
$lignes += "| Mesure | Valeur |"
$lignes += "| --- | --- |"
$lignes += "| Service cible | $cible |"
$lignes += "| Panne provoquee (T0) | $($t0.ToString('HH:mm:ss')) |"
if ($detecte) {
    $lignes += "| Alerte en firing | $alerteNom a $($detecte.ToString('HH:mm:ss')) |"
    $lignes += "| Delai de detection | $([int]($detecte - $t0).TotalSeconds) s |"
} else {
    $lignes += "| Alerte en firing | AUCUNE dans le delai de $TimeoutAlerte s |"
}
$lignes += "| Restauration | $($tRestaure.ToString('HH:mm:ss')) |"
if ($resolu) {
    $lignes += "| Alerte resolue | $($resolu.ToString('HH:mm:ss')) ($([int]($resolu - $tRestaure).TotalSeconds) s apres la restauration) |"
} else {
    $lignes += "| Alerte resolue | pas dans le delai de $TimeoutResolution s |"
}
$lignes += ""
$lignes += "Preuves : pods.txt, events.txt (fenetre de l'incident), events-complets.txt, describe-*.txt, logs-*.txt, alertes.json"
$lignes | Out-File -Encoding utf8 "$dossier\resume.md"

Write-Host ""
Get-Content "$dossier\resume.md"