# Scenario 2 : memoire-insuffisante

| Mesure | Valeur |
| --- | --- |
| Service cible | currencyservice |
| Panne provoquee (T0) | 20:15:15 |
| Alerte en firing | PodNonPret a 20:17:31 |
| Delai de detection | 136 s |
| Restauration | 20:17:33 |
| Alerte resolue | pas dans le delai de 300 s |

Preuves : pods.txt, events.txt, describe-*.txt, logs-*.txt, alertes.json
