# Gérer les codes du clavier

[English version](keypad-codes.md)

Ce guide montre comment lister, créer, modifier, désactiver et supprimer les
codes du Keypad avec l'intégration, d'abord à la main, puis dans des scripts
et des automatisations.

## À savoir avant de commencer

- **Vos codes existants sont protégés.** L'intégration ne modifie, ne
  désactive et ne supprime que les codes dont le nom commence par `HA-`. Les
  autres (créés dans l'app Nuki) sont seulement listés ; toute tentative de
  les changer est refusée sans même contacter la serrure.
- **Le préfixe `HA-` est ajouté tout seul** au nom d'un nouveau code s'il
  manque : `Livraison` devient `HA-Livraison`. Le nom complet fait au plus
  20 caractères (préfixe compris).
- **Règles d'un code**, vérifiées avant l'envoi : 6 chiffres, de 1 à 9
  uniquement (pas de 0), ne commençant pas par « 12 ».
- **Réservé aux administrateurs.** Un script lancé par un utilisateur non
  administrateur est refusé ; les automatisations fonctionnent toujours.
- **Un code généré n'est montré qu'une fois**, dans la réponse de l'action
  qui le crée : notez-le ou envoyez-le tout de suite (voir les exemples plus
  bas). Un code que vous fournissez n'est pas renvoyé. Les codes
  n'apparaissent jamais dans les journaux, les attributs ni les diagnostics.
- **Chaque action se connecte à la serrure** en Bluetooth, puis vérifie le
  résultat en relisant la liste des codes. Comptez quelques secondes.
  Fermez l'app Nuki sur les téléphones proches si la serrure ne répond pas :
  elle n'accepte qu'une connexion à la fois.
- **Une connexion ratée est retentée** après 5, 15 et 30 secondes : avec un
  signal faible, une action peut prendre une à trois minutes avant de
  réussir ou d'abandonner. Seule la connexion est retentée : une fois la
  modification reçue par la serrure, une erreur est signalée telle quelle et
  la modification n'est jamais envoyée deux fois. Listez les codes avant de
  réessayer à la main.
- Si vous avez plusieurs serrures, choisissez-la dans le champ
  `config_entry_id` de chaque action. Avec une seule serrure, ce champ est
  inutile.

## Lancer une action à la main

1. Ouvrez **Outils de développement**, onglet **Actions**.
2. Choisissez l'action, par exemple « Nuki BLE (unofficial) : Lister les
   codes clavier ».
3. Remplissez les champs dans le formulaire, ou passez en **mode YAML** pour
   coller les exemples de ce guide.
4. Cliquez sur **Exécuter l'action**. La réponse (liste, nouveau code…)
   s'affiche sous le bouton.

## Voir les codes

```yaml
action: nuki_ble.list_keypad_codes
```

Réponse (extrait) :

```yaml
codes:
  - code_id: 8197
    name: HA-Livraison
    enabled: true
    managed: true
    time_limited: true
    allowed_from: "2026-12-24T07:00:00+00:00"
    allowed_until: "2026-12-24T18:00:00+00:00"
    weekdays: [...]
    from_time: null
    until_time: null
    created: "..."
    last_active: "..."
    lock_count: 0
```

- `code_id` : l'identifiant du code. **C'est lui qu'il faut donner pour
  modifier, activer, désactiver ou supprimer un code.**
- `managed` : `true` si le code a été créé par l'intégration (nom en `HA-`).
- Les dates (`allowed_from`, `allowed_until`, `created`, `last_active`)
  sont en UTC. Dans un modèle, `as_datetime()` les convertit pour les
  comparer à `now()`.
- Les codes eux-mêmes ne sont jamais renvoyés par cette action.
- `refresh: false` renvoie la dernière liste lue sans se connecter à la
  serrure.

## Créer un code

### Code permanent, tiré au hasard

```yaml
action: nuki_ble.add_keypad_code
data:
  name: Famille
```

La réponse contient le `code_id` et le `code` à 6 chiffres choisi par
l'intégration (il respecte les règles et n'existe pas déjà).

### Code choisi

```yaml
action: nuki_ble.add_keypad_code
data:
  name: Femme de ménage
  code: "385729"
```

Mettez le code entre guillemets. Un code qui ne respecte pas les règles est
refusé avant tout envoi.

### Code temporaire (entre deux dates)

```yaml
action: nuki_ble.add_keypad_code
data:
  name: Livraison
  valid_from: "2026-12-24 08:00:00"
  valid_until: "2026-12-24 19:00:00"
```

Les dates sans fuseau horaire sont dans le fuseau de Home Assistant. Après
`valid_until`, la serrure refuse le code ; il reste dans la liste jusqu'à ce
que vous le supprimiez (voir l'automatisation de nettoyage plus bas).

### Code récurrent (certains jours, à certaines heures)

```yaml
action: nuki_ble.add_keypad_code
data:
  name: Ménage
  weekdays: [tuesday, friday]
  window_from: "08:30:00"
  window_until: "12:00:00"
```

- `weekdays` : `monday` à `sunday`. Sans ce champ, tous les jours.
- `window_from` et `window_until` vont ensemble : la plage horaire
  quotidienne, à l'heure locale de la serrure.
- Vous pouvez combiner dates, jours et plage horaire.

## Modifier un code

Donnez le `code_id` et **seulement ce qui change** ; le reste est conservé.

```yaml
action: nuki_ble.update_keypad_code
data:
  code_id: 8197
  valid_until: "2026-12-31 23:59:00"
```

Changer le code lui-même (la réponse ne le répète pas) :

```yaml
action: nuki_ble.update_keypad_code
data:
  code_id: 8197
  code: "947318"
```

Retirer une restriction pour rendre le code valable sans limite :

| Champ | Effet |
| --- | --- |
| `clear_dates: true` | Retire les dates de début et de fin |
| `clear_weekdays: true` | Valable tous les jours |
| `clear_window: true` | Valable à toute heure |

## Désactiver ou réactiver un code

Un code désactivé reste dans la serrure mais n'ouvre plus. Pratique pour
couper un accès temporairement sans perdre ses réglages.

```yaml
action: nuki_ble.disable_keypad_code
data:
  code_id: 8197
```

```yaml
action: nuki_ble.enable_keypad_code
data:
  code_id: 8197
```

## Supprimer un code

```yaml
action: nuki_ble.delete_keypad_code
data:
  code_id: 8197
```

La suppression est définitive. Elle n'est possible que pour un code `HA-`.

## Dans des scripts et des automatisations

### Créer un code invité et le recevoir par notification

Un script à lancer depuis un bouton du tableau de bord : il crée un code
valable 24 heures et l'envoie dans une notification. Remplacez
`notify.notify` par votre service de notification.

```yaml
sequence:
  - action: nuki_ble.add_keypad_code
    data:
      name: Invite
      valid_from: "{{ now().strftime('%Y-%m-%d %H:%M:%S') }}"
      valid_until: "{{ (now() + timedelta(days=1)).strftime('%Y-%m-%d %H:%M:%S') }}"
    response_variable: nouveau
  - action: notify.notify
    data:
      title: Code invité
      message: >-
        Code {{ nouveau.code }} valable jusqu'à demain
        {{ (now() + timedelta(days=1)).strftime('%H:%M') }}.
```

La notification contient le code : envoyez-la seulement à un appareil de
confiance.

### Supprimer chaque nuit les codes `HA-` expirés

```yaml
triggers:
  - trigger: time
    at: "03:00:00"
actions:
  - action: nuki_ble.list_keypad_codes
    response_variable: liste
  - repeat:
      for_each: >-
        {% set ns = namespace(ids=[]) %}
        {% for c in liste.codes
           if c.managed and c.time_limited and c.allowed_until
              and as_datetime(c.allowed_until) < now() %}
          {% set ns.ids = ns.ids + [c.code_id] %}
        {% endfor %}
        {{ ns.ids }}
      sequence:
        - action: nuki_ble.delete_keypad_code
          data:
            code_id: "{{ repeat.item }}"
```

Seuls les codes `HA-` sont pris en compte (`managed`), et l'intégration
refuserait de toute façon les autres.

### Réagir à l'utilisation d'un code

L'événement `nuki_ble_keypad_action` est décrit dans le
[README](../README.fr.md#événement). Par exemple, supprimer un code à usage
unique dès qu'il a servi :

```yaml
triggers:
  - trigger: event
    event_type: nuki_ble_keypad_action
    event_data:
      result: SUCCESS
      managed: true
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.code_name.startswith('HA-Unique') }}"
actions:
  - action: nuki_ble.delete_keypad_code
    data:
      code_id: "{{ trigger.event.data.code_id }}"
```

L'événement arrive à la lecture suivante de la serrure : comptez de quelques
secondes à l'intervalle de lecture.

## Messages d'erreur

| Message | Cause et solution |
| --- | --- |
| « Refusé : … was not created by this integration » | Le code n'a pas de nom en `HA-`. C'est voulu : gérez-le dans l'app Nuki. |
| « Demande invalide : A keypad code has exactly 6 digits » (ou « no 0 », « must not start with "12" ») | Le code ne respecte pas les règles. |
| « Demande invalide : The name is limited to 20 bytes » | Raccourcissez le nom (le préfixe `HA-` compte). |
| « Indiquez le début et la fin de la plage horaire quotidienne » | `window_from` et `window_until` vont ensemble. |
| « Rien à modifier » | `update_keypad_code` sans aucun champ à changer. |
| « La communication avec la serrure a échoué » | Serrure hors de portée ou occupée (app Nuki ouverte à proximité), après plusieurs essais. Améliorez le signal ou réessayez plus tard. Si l'erreur est arrivée après la connexion, listez d'abord les codes : la modification a peut-être atteint la serrure. |
| « La serrure n'est pas joignable en Bluetooth pour le moment » | Aucun adaptateur ni proxy capable de se connecter n'entend la serrure, après plusieurs essais. |
| « La serrure n'a pas confirmé la modification » | La relecture ne montre pas le changement. Listez les codes pour voir l'état réel avant de réessayer. |
| « Plusieurs serrures sont configurées : choisissez-en une » | Remplissez `config_entry_id`. |
