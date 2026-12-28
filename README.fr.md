# Nuki BLE pour Home Assistant (non officiel)

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Validate](https://github.com/hexamus/ha-nuki-ble/actions/workflows/validate.yml/badge.svg)](https://github.com/hexamus/ha-nuki-ble/actions/workflows/validate.yml)
[![Integration](https://github.com/hexamus/ha-nuki-ble/actions/workflows/integration.yml/badge.svg)](https://github.com/hexamus/ha-nuki-ble/actions/workflows/integration.yml)

[English version](README.md)

> Projet communautaire **non officiel**. Il n'est ni affilié à Nuki Home
> Solutions GmbH, ni approuvé ou soutenu par elle. « Nuki » est sa marque.

Une intégration personnalisée pour Home Assistant qui communique avec une
serrure Nuki **directement en Bluetooth LE**, par le Bluetooth de Home
Assistant : sans Nuki Web, sans Bridge, sans ESP32. Elle sert surtout à
**gérer les codes du Keypad** (y compris des codes temporaires), à côté de la
serrure que vous avez peut-être déjà dans Home Assistant via Matter.

## Fonctions

- **Codes du clavier** : ajouter (la réponse donne l'ID, et le code s'il a
  été généré), modifier, activer, désactiver, supprimer et lister, avec dates
  de validité, jours de la semaine et plage horaire quotidienne.
- **Événement** `nuki_ble_keypad_action` à chaque utilisation du clavier, codes
  faux compris.
- **Capteurs** : état de la serrure, capteur de porte, batterie, dernière
  action, son déclencheur et son auteur (nom du code, du téléphone,
  « Matter »…).
- **Économe en batterie** : pas de connexion permanente. L'intégration se
  connecte, lit et se déconnecte.
- **Sûre par conception** : seuls les codes créés par l'intégration (nom
  commençant par `HA-`) peuvent être modifiés ou supprimés ; les codes et les
  PIN n'apparaissent jamais dans les journaux, les attributs ni les
  diagnostics ; l'entité serrure est désactivée par défaut.

## Appareils pris en charge

| Appareil | État |
| --- | --- |
| Smart Lock Pro 5e génération (protocole Ultra), Keypad 2 | Testé |
| Smart Lock Ultra | Même protocole, devrait fonctionner (non testé) |
| Smart Lock 1re à 4e génération | Pris en charge par pyNukiBT, non testé ici |
| Opener, Keypad sans serrure | Non pris en charge |

Prérequis : Home Assistant 2025.10 ou plus récent, et un adaptateur Bluetooth
ou un [proxy Bluetooth ESPHome](https://esphome.io/components/bluetooth_proxy.html)
avec connexions actives, à portée de la serrure. Les récepteurs qui ne font
qu'écouter (par exemple le proxy Bluetooth des Shelly) gardent les entités
disponibles et captent le signal de changement d'état de la serrure, mais ne
peuvent pas s'y connecter : les lectures et les actions passent toujours par
un adaptateur ou un proxy qui sait se connecter.

Vous avez testé une autre serrure, un autre clavier ou un autre adaptateur
Bluetooth ? Partagez le résultat dans un
[rapport de test matériel](https://github.com/hexamus/ha-nuki-ble/issues/new?template=hardware_report.yml).

## Installation

Avec [HACS](https://hacs.xyz/) : HACS › ⋮ › Dépôts personnalisés, ajoutez
`https://github.com/hexamus/ha-nuki-ble` de type **Intégration**, installez
« Nuki BLE (unofficial) » et redémarrez Home Assistant.

À la main : copiez `custom_components/nuki_ble` dans votre dossier
`config/custom_components` et redémarrez Home Assistant.

## Configuration

1. Dans l'app Nuki, vérifiez que l'appairage Bluetooth est autorisé et notez
   le code PIN de sécurité de la serrure (6 chiffres sur une 5e génération).
2. Mettez la serrure en mode appairage : appui d'environ 5 secondes sur son
   bouton.
3. Home Assistant découvre en général la serrure ; sinon, ajoutez
   l'intégration « Nuki BLE (unofficial) » et choisissez la serrure.
4. Saisissez le code PIN de sécurité.

L'appairage ajoute **une** autorisation nommée « Home Assistant » à la serrure
et ne change rien d'autre. Les clés d'appairage et le PIN sont stockés dans
l'entrée de configuration.

### Options

- **Intervalle de lecture** (60 minutes par défaut) : temps entre deux
  lectures régulières.
- **Entité de serrure liée** : si la serrure est aussi dans Home Assistant par
  une autre intégration (Matter par exemple), choisissez cette entité. Quand
  son état change, l'intégration relit la serrure quelques secondes plus tard :
  la dernière action, son auteur et les événements du clavier arrivent vite.

La serrure est aussi lue quand son annonce Bluetooth signale un changement, et
après chaque action. Après une lecture échouée, elle est relue après 1, puis
2, puis toutes les 5 minutes jusqu'à ce qu'une lecture réussisse.

## Entités

| Entité | Description |
| --- | --- |
| État de la serrure | verrouillée, déverrouillée, ouverte… |
| Capteur de porte, Porte | État du capteur de porte (indisponible s'il n'y en a pas) |
| Batterie | Niveau de batterie de la serrure |
| Batterie, En charge | Batterie critique et charge de la serrure |
| Batterie du clavier, Batterie du capteur de porte | Batterie critique des accessoires |
| Dernière action, Déclencheur de la dernière action, Dernière action par | D'après le journal de la serrure |
| Dernière lecture | Date de la dernière lecture de la serrure. Les entités affichent l'état de cette lecture, y compris après un redémarrage, jusqu'à la suivante |
| Force du signal | **Désactivée par défaut.** Force (dBm) des annonces de la serrure telles que Home Assistant les reçoit (meilleur récepteur, y compris ceux qui ne font qu'écouter), mise à jour chaque minute sans connexion. L'attribut *Signal (récepteurs pouvant se connecter)* est celui qui compte pour les connexions : vers -80 dBm ou moins, elles échouent souvent |
| Serrure | **Désactivée par défaut.** Verrouiller, déverrouiller et ouvrir en Bluetooth |

## Actions

Guide pas à pas avec des exemples (codes temporaires, code invité par
notification, nettoyage automatique) : [Gérer les codes du clavier](docs/keypad-codes.fr.md).

Toutes les actions acceptent un `config_entry_id` facultatif (utile seulement
avec plusieurs serrures).

| Action | Description |
| --- | --- |
| `nuki_ble.add_keypad_code` | Ajoute un code. `HA-` est ajouté au nom s'il manque. Sans `code`, un code valide est tiré au hasard. Renvoie l'ID, et le code seulement s'il a été généré. |
| `nuki_ble.update_keypad_code` | Modifie le nom, le code, les dates, les jours ou la plage horaire d'un code `HA-` |
| `nuki_ble.enable_keypad_code`, `nuki_ble.disable_keypad_code` | Active ou désactive un code `HA-` |
| `nuki_ble.delete_keypad_code` | Supprime un code `HA-` |
| `nuki_ble.list_keypad_codes` | Renvoie tous les codes (sans les codes eux-mêmes), chacun avec `managed` |

Règles des codes (vérifiées avant tout envoi) : 6 chiffres de 1 à 9 (pas de
0), ne commençant pas par « 12 ». Les dates sans fuseau horaire sont dans le
fuseau de Home Assistant ; la plage horaire quotidienne est à l'heure locale
de la serrure. Chaque modification est relue sur la serrure pour la confirmer.
Quand la connexion Bluetooth échoue, une action sur les codes se reconnecte
après 5, 15 et 30 secondes avant d'abandonner ; la modification elle-même
n'est jamais envoyée deux fois. Verrouiller, déverrouiller et ouvrir ne font
qu'un essai.

Exemple : un code pour une livraison, valable une journée.

```yaml
action: nuki_ble.add_keypad_code
data:
  name: Livraison
  valid_from: "2026-12-24 08:00:00"
  valid_until: "2026-12-24 19:00:00"
response_variable: nouveau_code
```

`nouveau_code` contient alors `code_id` et `code` : transmettez le code à la
personne qui en a besoin, par exemple dans une notification.

## Événement

`nuki_ble_keypad_action` est émis pour chaque utilisation du clavier trouvée
dans le journal de la serrure :

| Champ | Description |
| --- | --- |
| `code_id`, `code_name` | Le code utilisé (vide pour un code faux) |
| `managed` | `true` si le code a été créé par l'intégration |
| `action` | L'action configurée sur le clavier, par exemple `UNLATCH` |
| `result` | `SUCCESS`, `INVALID_CODE`… |
| `timestamp`, `log_index` | L'heure, et la position dans le journal |
| `config_entry_id` | La serrure |

Exemple : être prévenu quand un code faux est saisi.

```yaml
triggers:
  - trigger: event
    event_type: nuki_ble_keypad_action
    event_data:
      result: INVALID_CODE
actions:
  - action: notify.notify
    data:
      message: "Code faux saisi sur le clavier"
```

Un code faux ne change pas l'état de la serrure : il apparaît à la lecture
suivante (au plus tard après l'intervalle de lecture).

## Sécurité et vie privée

- Aucun déverrouillage ni ouverture, sauf par l'entité serrure, désactivée par
  défaut. Les actions sur les codes ne font jamais bouger la serrure.
- Les codes qui n'ont pas été créés par l'intégration sont en lecture seule.
- Les actions sur les codes sont réservées aux administrateurs. Les
  automatisations fonctionnent toujours ; un script lancé par un utilisateur
  non administrateur est refusé.
- Un code n'est renvoyé que par `add_keypad_code`, quand l'intégration l'a
  généré. Un code que vous fournissez n'est jamais renvoyé. Les codes ne
  sont jamais journalisés ni mis dans les attributs des entités.
- Les diagnostics masquent les clés, le PIN, l'adresse, les noms et l'ID Nuki.

## Dépannage

- **La serrure est visible mais chaque connexion expire.** La serrure n'accepte
  qu'une connexion Bluetooth à la fois : fermez l'app Nuki sur les téléphones
  proches (ou coupez leur Bluetooth quelques minutes). Si ça échoue encore
  alors que l'app Nuki se connecte bien, l'adaptateur Bluetooth est peut-être
  bloqué : débranchez-le et rebranchez-le (pour un adaptateur passé à une
  machine virtuelle, redémarrer Home Assistant ne suffit pas).
- **Signal faible.** Vers −80 dBm, les annonces arrivent mais les connexions
  échouent souvent. Rapprochez l'adaptateur ou ajoutez un proxy Bluetooth
  ESPHome près de la porte. Regardez l'attribut *Signal (récepteurs pouvant se
  connecter)* du capteur de force du signal : un Shelly ou un autre proxy qui
  ne fait qu'écouter peut afficher un bon signal alors que les récepteurs
  capables de se connecter entendent à peine la serrure.
- **Home Assistant demande de réauthentifier la serrure.** Le code PIN de
  sécurité a été changé dans l'app Nuki ; saisissez le nouveau dans le
  formulaire de réauthentification.
- Un avertissement sur la version de `construct` vient de pyNukiBT ; il est
  sans conséquence.

## Bibliothèque, outil en ligne de commande et développement

Voir le [README en anglais](README.md#library-and-command-line-tool) : la
bibliothèque `nuki_ble_lib`, l'outil `nuki-ble` pour tester une serrure depuis
n'importe quelle machine Linux, et les tests. Détails du protocole :
[docs/protocol-notes.md](docs/protocol-notes.md).

## Crédits et licence

MIT. Voir [NOTICE.md](NOTICE.md) pour les projets sur lesquels ce travail
s'appuie.
