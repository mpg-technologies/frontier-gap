# Brief: meeting-room booking service

Northwind has offices in London and New York, plus a few smaller sites. Staff book meeting rooms through an internal tool, and the old one keeps double-booking rooms, especially around the clock changes in spring and autumn. We want a small, reliable booking service to replace it. A separate team will build the screens; you build the service behind them.

## What people need to do

- **See the rooms**: each room has a name, how many people it seats, and the time zone of the office it is in.
- **Book a room** for a meeting: a title, who is organising it, how many people are coming, when it starts and how long it lasts.
- **Book a repeating meeting**: daily, or weekly on chosen weekdays, until a given date. A team's 9:30 stand-up should stay at 9:30 local time all year.
- **Never be double-booked.** If a repeating meeting would clash with something on even one of its dates, tell the organiser exactly which dates clash and book nothing, so they can fix it and try again.
- **Cancel** a whole booking, or just one occurrence of a repeating meeting ("no stand-up on the 14th").
- **See a room's schedule** for a range of dates, with repeating meetings shown as individual occurrences.
- **Remove a room** when an office is reorganised.

## Rules we already know

- Meetings start on the quarter hour and last a whole number of quarter hours.
- The shortest meeting is 15 minutes and the longest is 4 hours.
- You can't book a meeting that starts in the past.
- You can't invite more people than the room seats.

## How it will be checked

The exact API is in [contract.md](contract.md). It is fixed: an automated test suite will call it over HTTP. How you structure the code behind it is up to you, and the quality of that code and design matters as much as whether it works. Other developers will keep changing this service after you hand it over.
