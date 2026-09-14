# Idées de dernier recours — non implémentées

Ce fichier liste des idées écartées comme solution principale, gardées de côté
au cas où tout le reste échoue. **Rien ici n'est codé.**

---

## "Handoff surveillé" (garde-fou lors du passage manuel → auto)

**Idée** : quand l'utilisateur clique sur "Auto" dans fanctl, l'app garde les
ventilos forcés en interne quelques instants de plus, surveille la température,
et ne relâche vraiment la main à l'EC que quand c'est redescendu à un niveau
jugé sûr. Si la température remonte au-delà d'un seuil (ex. 80 °C) pendant que
l'EC est censé gérer, fanctl re-force le mode manuel automatiquement.

**Pourquoi c'est écarté comme solution principale** (jugement de l'utilisateur,
2026-09-12) : c'est un pansement qui compense l'absence de contrôle fin, pas un
vrai fix. Le défaut principal : si l'EC coupe les ventilos à 0 RPM pendant
plusieurs minutes une fois l'auto ré-engagé (ce qui a été *observé en direct*,
cf. [[pwm-manuel-fonctionnel]] ci-dessous), le seuil de sécurité à 80 °C peut
très bien être dépassé avant que le garde-fou n'ait le temps de réagir et de
reprendre la main — la fenêtre de latence de l'EC peut suffire à faire grimper
la température de 65 °C à 90 °C. Une protection qui déclenche *après coup* ne
protège pas le plafond de 80 °C qu'on veut garantir, elle limite juste les
dégâts une fois qu'ils sont déjà en cours.

**Quand la reconsidérer** : si jamais la piste du contrôle PWM direct (voir
`README.md` / historique de conversation) s'avère impossible à maintenir en
pratique (ex. instabilité, conflit avec l'EC, régression après mise à jour
noyau/BIOS), ce garde-fou reste une meilleure protection que rien — mais en
dernier recours seulement, pas comme solution de confort.

---

## Contexte technique (pour mémoire)

Test du 2026-09-12 : `pwm1_enable=1` est accepté par le driver `hp-wmi` et
`pwm1` (0-255) donne un **vrai contrôle proportionnel** des deux ventilos
(vérifié : 60→~1400/1300 RPM, 130→~2700/2600, 200→~4000/4000, 255→~5200/5500).
Ce n'est donc pas un simple interrupteur tout-ou-rien — une vraie courbe
logicielle personnalisée est possible via l'interface standard `hwmon`, sans
passer par nbfc-linux ni par un accès bas niveau à l'EC. C'est la piste
principale à privilégier plutôt que ce garde-fou.

Repassage en mode auto (`pwm1_enable=2`) après le test : les deux ventilos sont
tombés à 0 RPM à 64 °C et sont restés ainsi ~56 secondes avant de redémarrer
spontanément à 73 °C — confirmant que le comportement "boude puis réagit tard"
de l'EC est reproductible à la demande, même en partant d'une température
modérée (pas besoin d'un démarrage à froid pour le déclencher).
