# Scenario 1 : image-inexistante

| Mesure | Valeur |
| --- | --- |
| Service cible | emailservice |
| Panne provoquee (T0) | 20:08:46 |
| Alerte en firing | PodNonPret a 20:11:02 |
| Delai de detection | 136 s |
| Restauration | 20:11:04 |
| Alerte resolue | 20:11:49 (46 s apres la restauration) |

Preuves : pods.txt, events.txt, describe-*.txt, logs-*.txt, alertes.json
