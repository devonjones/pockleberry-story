# Alarms (on the Voice PE)

Alarms are stored, scheduled and rung **on the Voice PE**, so they ring even when Home Assistant is
restarting or down. The device package is its own repo,
[devonjones/pockleberry-alarms](https://github.com/devonjones/pockleberry-alarms) (MIT): each alarm is
hour + minute + a weekday bitmask or one date; ringing uses the Voice PE's timer ring.

Everything about what she said happens here, off the box: the automation's alarm phrases (and the
fallback agent) send the whole sentence to the storyteller, `parse_alarm()` turns it into
hour/minute/days/date, `alarm_command()` calls the device's `alarm_set` / `alarm_delete` /
`alarm_list` through HA and reads the list back before saying "Okay".

| She says | Stored |
|---|---|
| "set an alarm for 7" | once, next 7:00 AM (a bare hour is morning) |
| "wake me up at 6:30 pm tomorrow" | once, tomorrow 6:30 PM |
| "set an alarm for Wednesday at 5" | once, next Wednesday 5:00 AM |
| "every Thursday at 5", "Wednesdays at 5", "Weds moving forward at 5" | every Thursday / Wednesday |
| "school day alarm for 7", "weekend alarm for 8:30", "every day at 7" | Mon–Fri / Sat–Sun / daily |
| "what alarms do I have" | reads them back |
| "cancel my alarm for 7" / "cancel my alarms" | that one / all |

Device YAML (Device Builder → the Voice PE → Edit), next to the Voice PE package:

```yaml
packages:
  pockleberry_alarms: github://devonjones/pockleberry-alarms/pockleberry_alarms.yaml@d3e017083b19ec7e98ae90a390aafa0203bc338f
```

The earlier trial of websterwh/ha-voice-alarms was replaced (no license; bundled sounds looked like
Google's alarm tones; only once/daily/weekdays/weekends).

While it rings: "Pockleberry" snoozes it (9 min, 3 times) and listens; "snooze" keeps the snooze,
"stop", "I'm up" or "stop the alarm" ends it for the day. A single press or the "stop" word ends it,
a double press snoozes. "Cancel/delete my alarm" deletes; "turn off the alarm" only ends today's ring.
