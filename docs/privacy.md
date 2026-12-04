# June privacy policy

Last updated: December 4, 2026

June is a personal assistant. It runs on a server you set up, and the June app on your iPhone is how you use it. This page says what the app does with your information.

## The short version

- June keeps your information on your own server. The June app talks only to the server you pair it with.
- We don't run a June service. We never receive your data, and we have no way to see it.
- There is no tracking, no advertising and no analytics in the app.
- If you set your server up to use Claude, some of what you ask June goes to Anthropic. See "June on Claude" below.
- Notifications reach your phone through Apple. On a new setup they carry no words. See "Notifications" below.

## What the app reads, and where it goes

The app only reads something after you allow it, and only to send it to your own server.

| What | Why | Where it goes |
|---|---|---|
| Calendar, reminders and contacts | To fill in your days and prepare for meetings | Your server |
| The date, place and size of your photos (not the pictures) | To fill in your days | Your server |
| Where you are when the app syncs, rounded to about 100 meters | To fill in your days | Your server |
| Messages you type and photos you attach in Chat | So June can answer | Your server |
| Meeting recordings you start | So June can write notes | Your server, which deletes the audio once the notes exist unless you ask it to keep it |
| What you say in a call | So you can talk to June | Turned into text on your phone. Only the text goes to your server. June's voice is made on your phone too |

Place names: to name a place, the app asks Apple Maps what is at a spot, using the location rounded as above. That request goes to Apple, under Apple's privacy policy. Only the resulting name goes to your server.

On the phone, the app keeps a pairing token in the iPhone Keychain, the server address and a few settings, and place names it already looked up. Face ID, Touch ID or your passcode is used on the phone only, to confirm a purchase, a command or a change to what June may do. The app never sees those.

## June on Claude

A server can run June on a model at home, or on Claude through Anthropic's API. The person who runs the server decides, and the app shows which model answered.

- **A model at home:** nothing goes to the cloud unless you choose a cloud agent for a message or task, and you can turn cloud agents off.
- **Claude:** your messages, and the notes, events and other items June looks up to answer them, are sent to Anthropic so Claude can reply. What Anthropic does with them is set by the API terms and privacy policy of whoever runs the server, and June doesn't control that.
- **What never goes to Anthropic:** the audio of recordings, and anything in the categories marked never send. A new setup starts with mail, messages, meetings, health, money and location, and you can change the list in Settings. A server set up before mail joined the list keeps the list it had. A server set up before meetings joined it gets meetings added, and a card on Today says so.
- **Meetings:** while meetings are on the never send list, their notes, transcripts and titles stay on your server, and a model at home writes the notes. Taking meetings off the list asks for Face ID, and lets Claude read them. Even then, a model at home writes the notes wherever there is one, the audio never leaves, and a notification about a meeting never carries its words. Passwords are never sent: sign-ins use your password manager, and June's model doesn't see them.
- Photos you attach to a message go to Anthropic only when Claude answers that message.

If you connect Claude (the Claude app or Claude Code) to your June server, Claude can read June's notes and add to them when you ask it to. That is a connection between your server and your Claude account.

## Notifications

When June has something for you, your server sends a notification to your phone through Apple's push service, the way every iPhone app's notifications travel. Apple handles it under Apple's privacy policy.

- **On a new setup, a notification carries no words.** It says only that June has something for you, and the app gets the words from your own server.
- **If the server's private notifications setting is turned off,** a notification carries a short title and one line, and those words pass through Apple. Anything from a category marked never send, anything about money and anything from a recorded meeting still arrives with no words.
- A server set up before that setting existed sends the words until it is turned on. `june doctor` on the server says which it is.

## What we collect

Nothing. The June app has no analytics, no crash reporting and no third-party code. It doesn't use advertising identifiers and doesn't track you across other companies' apps or sites.

Apple may show us anonymous crash and usage counts for TestFlight and the App Store, if you've allowed sharing with developers in iOS Settings. They don't include your June data.

## Your choices

- Each permission can be turned off in iOS Settings at any time. June then stops reading that source.
- Settings > Sources in the app lets you choose what June reads.
- Settings > Forget this phone removes this phone's pairing with the server.
- Your data lives on your server, so you can look at it and delete it there. Delete the server's data folder and June starts over.
- Deleting the app removes what it keeps on the phone.

June has no accounts, so there is nothing to sign up for or close.

## Children

June is not made for children under 13 and doesn't knowingly collect anything from them.

## Changes

If this policy changes, the new version goes on this page with a new date. The page's history is public in the project's repository.

## Questions

Open an issue at [github.com/gi-os/june/issues](https://github.com/gi-os/june/issues). Please don't put personal information in it.
