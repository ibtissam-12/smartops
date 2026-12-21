# Scenario 3 : service-arrete

| Mesure | Valeur |
| --- | --- |
| Service cible | productcatalogservice |
| Panne provoquee (T0) | 20:22:43 |
| Alerte en firing | ServiceArrete a 20:24:59 |
| Delai de detection | 136 s |
| Restauration | 20:25:00 |
| Alerte resolue | 20:26:02 (62 s apres la restauration) |

Preuves : pods.txt, events.txt, describe-*.txt, logs-*.txt, alertes.json
