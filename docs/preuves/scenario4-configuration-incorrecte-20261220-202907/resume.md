# Scenario 4 : configuration-incorrecte

| Mesure | Valeur |
| --- | --- |
| Service cible | frontend |
| Panne provoquee (T0) | 20:29:07 |
| Alerte en firing | PodNonPret a 20:31:23 |
| Delai de detection | 136 s |
| Restauration | 20:31:25 |
| Alerte resolue | pas dans le delai de 300 s |

Preuves : pods.txt, events.txt, describe-*.txt, logs-*.txt, alertes.json
