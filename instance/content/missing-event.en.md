# Why is my event not here?

{{ site_name }} collects events automatically from public websites. This is the
surest way to get your event into the calendar:

1. **Put it on a public website.** The site reads websites of municipalities,
   clubs, venues and regional calendars. It also reads **Instagram** if it knows
   your account (link it on your website or write to us) and it is a business or
   creator account. It does not read **Facebook or other social networks**: they
   do not allow their pages to be read automatically. An event that is only
   posted there is missing here.
2. **Mind two Instagram traps:** a collaboration post ("account A and account
   B") belongs only to the account named first, and only there can we read it.
   And we only look at the latest {{ instagram_posts }} posts of an account on each
   run, and none older than {{ instagram_max_age_days }} days: if you post a lot or
   announce early, post the announcement again shortly before the event.
3. **Write everything important as text:** the title, date, time, place and a
   sentence or two about what it is. Not only on a poster or flyer image: the
   site reads flyers only on some pages, and text is more reliable.
4. **Publish early**, ideally at least a week before. The search runs twice a
   week, up to four weeks ahead.
5. **A public calendar helps if it can be read:** also add the event to the event
   calendar of your municipality or district. Some calendars only show their
   dates after a click, only in an app or only as an image, and then the site
   cannot read them. A simple test: if you can find your event with a normal web
   search for its title and place, {{ site_name }} can find it too.

Still missing? {% if feedback_endpoint %}Send the address of your website using the
[feedback form](../feedback/) (type: event or source missing).{% else %}Send the address of
your website to
{{ mail_link('Source suggestion') }} or use the
[feedback form](../feedback/).{% endif %} After a short check it is added to the list of
sources that are checked on every run.
