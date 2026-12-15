# T07 — Proposition de contrat des événements

Version proposée `events-0.1`. Le groupe valide ce contrat avant le rejeu (T07) et son usage par T08 et T10. Il reprend l'enveloppe du cahier des charges (§4.2) et ajoute deux champs, `origin` et `batch_id`, à confirmer.

## Enveloppe (JSON UTF-8, une par message)

| Champ | Type | Règle |
| --- | --- | --- |
| `event_id` | UUID texte | Stable : UUID v5 de `source`, `event_type` et de l'identité de la ligne (clé, ou empreinte du contenu plus numéro d'occurrence pour une table sans clé). Un rejeu redonne le même identifiant. |
| `source` | texte | `telco`, `kkbox`, `amex` ou `bank`. |
| `customer_id` | texte | `<source>:<identifiant>` (DAT-01). Les identifiants des sources sont déjà anonymisés : aucune pseudonymisation supplémentaire n'est ajoutée. **À confirmer.** |
| `event_type` | texte | Dérivé des données : `payment` et `activity` (KKBox), `statement` (AmEx), `bank_transaction` (banque). Telco n'a pas d'historique daté : aucun événement. |
| `event_time` | texte | Temps métier, UTC, `AAAA-MM-JJTHH:MM:SSZ`. Une date devient minuit UTC. Les sources n'ont pas de fuseau : un horodatage sans fuseau est lu comme UTC. |
| `ingested_at` | texte | Instant d'émission par le producteur, même format. |
| `schema_version` | texte | `events-0.1`. |
| `origin` | texte | `replayed` (ligne historique rejouée) ou `synthetic` (événement fabriqué). Un événement `synthetic` a `is_simulated` vrai. |
| `is_simulated` | booléen | Vrai si la donnée est simulée (DAT-02). Repris de la colonne de la source (`is_simulated`, `is_synthetic`). |
| `batch_id` | texte ou null | Lot Silver d'origine (T05, T06). Facultatif. |
| `payload` | objet | Colonnes de la ligne hors identité et date. NaN et infinis deviennent `null`. |

## Sujets et partitionnement

Un sujet par source : `customer-events.<source>`, 3 partitions. La clé du message est `customer_id` : tous les événements d'un client restent dans une partition, dans l'ordre chronologique du rejeu. Un événement dont la source ne correspond pas au sujet est rejeté.

## Règles de traitement

| Sujet | Règle |
| --- | --- |
| Répétition | Même `event_id` reçu deux fois : un seul effet. Les répétitions sont comptées dans `events.consumer_offsets.duplicates`. |
| Progression | Enregistrée dans PostgreSQL, dans la même transaction que les effets. |
| Événement invalide | Placé dans `events.rejected_events` avec sa règle et son message d'origine. La consommation continue. Reprise par `retry-rejects` ou correction par `repair`. |
| Événement tardif | Jamais écarté. `is_late` est vrai si son `event_time` est antérieur de plus de 1 jour (réglable) au plus récent déjà vu dans la même partition. |
| Identification | `origin`, `is_simulated` et `batch_id` permettent de distinguer observé rejoué, simulé et synthétique. |
