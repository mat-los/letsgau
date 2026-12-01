# Warum ist mein Event nicht hier?

{{ site_name }} sammelt Veranstaltungen automatisch von öffentlichen Webseiten. So
kommt deine Veranstaltung am sichersten in den Kalender:

1. **Auf eine öffentliche Webseite stellen.** Die Seite liest Webseiten von
   Gemeinden, Vereinen, Veranstaltungsorten und regionalen Kalendern.
   **Instagram** liest sie auch, wenn sie dein Konto kennt (verlinke es auf deiner
   Webseite oder schreib uns) und es ein Business- oder Creator-Konto ist.
   **Facebook und andere soziale Netzwerke** liest sie nicht: Sie
   erlauben nicht, ihre Seiten automatisch abzufragen. Steht eine Veranstaltung
   nur dort, fehlt sie hier.
2. **Bei Instagram zwei Fallen beachten:** Ein gemeinsamer Beitrag („Konto A und
   Konto B“) gehört nur dem zuerst genannten Konto, und nur dort können wir ihn
   lesen. Und wir schauen pro Suche nur die neuesten {{ instagram_posts }} Beiträge
   eines Kontos an, und keine, die älter als {{ instagram_max_age_days }} Tage sind:
   Wer viel postet oder früh ankündigt, sollte die Ankündigung kurz vorher noch
   einmal posten.
3. **Alles Wichtige als Text schreiben:** den Titel, Datum, Uhrzeit, Ort und ein,
   zwei Sätze, worum es geht. Nicht nur auf einem Plakat oder Flyer-Bild: Flyer
   liest die Seite nur auf manchen Seiten, und Text ist zuverlässiger.
4. **Früh veröffentlichen**, am besten mindestens eine Woche vorher. Gesucht wird
   zweimal pro Woche, bis zu vier Wochen im Voraus.
5. **Ein öffentlicher Kalender hilft, wenn man ihn lesen kann:** Trag die
   Veranstaltung auch in den Veranstaltungskalender deiner Gemeinde oder deines
   Landkreises ein. Manche Kalender zeigen ihre Termine aber erst nach einem
   Klick, nur in einer App oder nur als Bild. Dann kann sie die Seite nicht lesen.
   Ein einfacher Test: Findest du deine Veranstaltung mit einer normalen
   Websuche, also mit Titel und Ort, dann findet sie auch {{ site_name }}.

Fehlt sie trotzdem? {% if feedback_endpoint %}Schick die Adresse deiner Webseite über das
[Feedback-Formular](../feedback/) (Art: Event oder Quelle fehlt).{% else %}Schick die Adresse
deiner Webseite an
{{ mail_link('Quelle vorschlagen') }} oder nutze
das [Feedback-Formular](../feedback/).{% endif %} Nach einer kurzen Prüfung kommt sie auf die
Liste der Quellen, die bei jedem Lauf abgefragt werden.
