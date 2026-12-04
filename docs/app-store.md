# Putting June on TestFlight and the App Store

This is the owner's guide: what to do in your Apple accounts, then the text to paste into App Store Connect. Everything else is in the repo. The app, the privacy manifest and the release script are done; you add your team, your key and your listing.

The order: enroll, make the app record, make a key, upload a build, test it on TestFlight, then submit it for review.

## Quick start: you've enrolled and made an API key

Do these in a terminal, in your `june` checkout, with everything committed. Each block is copy and paste.

**1. Put the key file somewhere private.** Use the `.p8` you downloaded when you made the API key:

```bash
mkdir -p ~/.appstoreconnect/private_keys
mv ~/Downloads/AuthKey_*.p8 ~/.appstoreconnect/private_keys/
chmod 600 ~/.appstoreconnect/private_keys/AuthKey_*.p8
```

**2. Put the key's three values in your Keychain.** Each command asks you for the value (nothing shows as you type, and nothing lands in your shell history). The first is the full path of the file from step 1, like `~/.appstoreconnect/private_keys/AuthKey_XXXXXXXXXX.p8`. The second is the Key ID, from the Keys page in App Store Connect. The third is the Issuer ID, shown at the top of that page:

```bash
security add-generic-password -U -s june-app-store-connect -a key-path -w
security add-generic-password -U -s june-app-store-connect -a key-id -w
security add-generic-password -U -s june-app-store-connect -a issuer-id -w
```

**3. Say which team and bundle ID to build for.** This asks for two values and writes `ios/Config/Signing.xcconfig`, which git ignores. The bundle ID must be the one you made in Certificates, Identifiers & Profiles and App Store Connect:

```bash
read "team?Team ID: "; read "bundle?Bundle ID: "
printf 'DEVELOPMENT_TEAM = %s\nJUNE_BUNDLE_ID = %s\n' "$team" "$bundle" > ios/Config/Signing.xcconfig
```

**4. Check the setup.** This builds and uploads nothing. It lists what is set and what is missing, and never prints a value:

```bash
ios/release.sh --doctor
```

It should end with "Ready."

**5. Cut a TestFlight build.**

```bash
ios/release.sh
```

It takes a few minutes. When it says "Uploaded", wait for App Store Connect to process the build (usually under 30 minutes). Then it appears in App Store Connect > your app > TestFlight, and internal testers can install it. For external testers and the App Store, see steps 5 and 6 below.

If it fails, the script names the step, and the full output is in `ios/release-build/archive.log` or `export.log` (with your key and issuer IDs blanked out):

| It says | What it means |
|---|---|
| "No App Store Connect key path / ID / issuer ID" | Step 2 isn't done, or a value was left blank. `ios/release.sh --doctor` shows which |
| A certificate or profile can't be created, or the account has no permission | The key needs a higher role. In App Store Connect, make a new key with Admin access and redo step 2 |
| The bundle ID isn't registered, or no app matches it | The bundle ID in `Signing.xcconfig` doesn't match the one in App Store Connect. Fix step 3, or make the app record (step 2 below) |
| macOS asks to let `codesign` use a key | Choose Always Allow |

## What the repo already does

- `ios/Config/June.xcconfig` holds the bundle ID, version and build number. Your own values go in `ios/Config/Signing.xcconfig`, which git ignores.
- `ios/release.sh` archives, exports for App Store Connect and uploads. The build number goes up on its own.
- `ios/June/PrivacyInfo.xcprivacy` is the privacy manifest. `ITSAppUsesNonExemptEncryption` is `NO` in the app's Info.plist.
- A fresh install opens with a welcome, and the app runs on sample data with no server. That is what App Review sees.
- `ios/screenshots.sh` makes the App Store screenshots in `ios/screenshots/`.
- `ios/install.sh` still installs on your own phone with a free Apple ID. It ignores `Signing.xcconfig`. A free Apple ID can't sign Push Notifications, so it builds without that capability: notifications only arrive on TestFlight and App Store builds.

## One-time steps

### 1. Enroll

1. Go to [developer.apple.com/programs/enroll](https://developer.apple.com/programs/enroll) and enroll in the Apple Developer Program (99 USD a year).
2. Choose individual or organization. This sets the seller name shown on the App Store page: an individual's legal name, or the organization's name (which needs a D-U-N-S number). You can't change it later without a new enrollment.
3. Wait for the confirmation. It can take a few days.
4. In your account, open Membership details and copy your **Team ID** (10 characters).

### 2. Make the app

1. Pick a bundle ID you own, in reverse-domain form, like `com.yourname.june`. `io.github.gi-os.june` also works if that is already registered to your paid team.
2. [Certificates, Identifiers & Profiles](https://developer.apple.com/account/resources/identifiers/list) > Identifiers > + > App IDs > App. Enter the description and the explicit bundle ID. June needs one capability: tick **Push Notifications**, so June can reach you when the app is closed. Leave the rest off (no iCloud, no sign in with Apple). The project's entitlement says `development`; the export for App Store Connect re-signs it as `production`.
3. [App Store Connect](https://appstoreconnect.apple.com) > Apps > + > New App:
   - Platform: iOS. Primary language: English (U.S.).
   - Bundle ID: the one you just made.
   - SKU: anything unique, like `june-ios`.
   - Name: "June" is very likely taken, and App Store Connect tells you when you try. Names can be 30 characters at most, and must be unique across the store. Try, in this order:
     1. `June: Your Home AI`
     2. `June, Personal AI`
     3. `June at Home`

     Avoid anything with "Home Assistant" in it: that is someone else's name.
4. Copy `ios/Config/Signing.example.xcconfig` to `ios/Config/Signing.xcconfig` and fill in your Team ID and bundle ID. Git ignores that file. Don't commit your team ID or bundle ID.

### 3. Make an API key and keep it safe

The release script signs and uploads with an App Store Connect API key, so it never needs your Apple ID password.

1. App Store Connect > Users and Access > Integrations > App Store Connect API > Team Keys > +.
2. Name it "June release". Access: App Manager. (If the first upload says it can't create a certificate or profile, make the key with Admin access instead, or create the Apple Distribution certificate once in Xcode > Settings > Accounts > Manage Certificates.)
3. Download the `.p8` file. Apple lets you download it once. Note the **Key ID** in its row, and the **Issuer ID** at the top of the page.
4. Move the file somewhere private, and lock it down:

   ```bash
   mkdir -p ~/.appstoreconnect/private_keys
   mv ~/Downloads/AuthKey_*.p8 ~/.appstoreconnect/private_keys/
   chmod 600 ~/.appstoreconnect/private_keys/AuthKey_*.p8
   ```

5. Put the three values in your Keychain (the quick start above has the same commands). Each command asks for the value, so it never lands in your shell history. For the first one, enter the full path of the `.p8` file:

   ```bash
   security add-generic-password -U -s june-app-store-connect -a key-path -w
   security add-generic-password -U -s june-app-store-connect -a key-id -w
   security add-generic-password -U -s june-app-store-connect -a issuer-id -w
   ```

   `release.sh` reads them from there. You can also set `ASC_KEY_PATH`, `ASC_KEY_ID` and `ASC_ISSUER_ID` in the environment instead. The script never prints them, never writes them to a file and blanks them out of its logs. Never commit the `.p8`, paste it in chat or send it to anyone.

### 4. Upload the first build

Run the checks in `AGENTS.md` first, with everything committed. Then:

```bash
ios/release.sh
```

It archives, exports with the `app-store-connect` method and uploads. The build appears in App Store Connect > your app > TestFlight after processing, usually within 30 minutes. App Store Connect doesn't ask about encryption, because the app says it uses only the system's HTTPS.

- `ios/release.sh --no-upload` makes the `.ipa` in `ios/release-build/export` and sends nothing.
- `ios/release.sh --doctor` checks your setup and prints what is missing, without building or uploading.
- `ios/release.sh --check` archives unsigned and needs no account. It only proves the project builds for release.
- Each run gets a new build number from the UTC time, like `261201.1530`. App Store Connect wants each upload to be higher than the one before, and this always is.
- The version people see is `MARKETING_VERSION` in `ios/Config/June.xcconfig`. Change it by hand for a new store version (1.0, 1.1, and so on).

### 5. TestFlight

Internal testers (up to 100, and there's no review):

1. App Store Connect > Users and Access > invite each person. They must accept.
2. TestFlight > Internal Testing > + > name the group, add the testers and pick the build. They get the TestFlight app invite by email.

External testers, with a public link (up to 10,000, with a one-time review per version):

1. TestFlight > External Testing > + > name the group.
2. Test Information: a description, the feedback address you want testers to write to, and your contact details for Apple. Paste the **Review notes** below.
3. Add the build and submit it for Beta App Review. The first build of each version takes about a day.
4. Once approved: the group > Enable Public Link. Set the tester limit, then share the link. Testers need the TestFlight app and iOS 26 or later.

Builds expire in TestFlight after 90 days.

### 6. Submit for review

App Store Connect > your app > the iOS App version:

1. Paste the listing text below, and upload the screenshots from `ios/screenshots/`.
2. Pick the build.
3. App Privacy: answer **Data Not Collected**. See "Privacy" below for why.
4. Age rating: answer the questionnaire honestly. June has no user-made content, no ads and no objectionable material, so expect 4+. If the Browser screen has shipped, answer yes to unrestricted web access.
5. Category: Productivity, with Lifestyle as the second.
6. Price: Free. Availability: the countries you want.
7. In the EU, App Store Connect asks you to say whether you are a trader (Business > Compliance > Digital Services Act). If you are, your address and contact details show on the product page there. That is your decision.
8. Content rights: no third-party content. The backgrounds are public-domain paintings.
9. Review notes: paste the text below. Sign-in required: No.
10. Add for Review, then Submit. Review usually takes a day or two.

## Listing

**Name** (30 characters at most): see step 2.

**Subtitle** (29):
`A quiet AI that lives at home`

**Promotional text** (120, can change any time):
`Your days, notes and chats in one quiet place. June runs on a server you set up, and you choose what it reads.`

**Description:**

```text
June is a personal AI that lives on a server you set up at home. It keeps a wiki of your life, fills in a page for each day, sends a short morning brief and helps you get things done. You talk to it here, by text or by voice.

June needs its own server. You set it up once with the guide at github.com/gi-os/june. Until then, the app shows sample data, so you can look around first.

WHAT YOU GET
• Today: a short brief, and cards for what needs you
• Days: a page for each day, filled in from your calendar, reminders, photos and places
• Chat: ask June anything, by text or by voice
• Map: your projects and ideas, laid out on boards
• Learned: what June worked out overnight, with Undo
• Asks first: June proposes things that cost money, and you approve them with Face ID

YOUR DATA STAYS YOURS
• The app talks only to the server you pair it with
• No accounts, no tracking, no ads and no analytics
• You choose what June reads: Calendar, Reminders, Contacts, Photos and Location are all optional
• June can run on a model at home, or on Claude through the API. Whoever sets up the server decides. With Claude, what June reads to answer you is sent to Anthropic, and the app says so

The code is public at github.com/gi-os/june.
```

**Keywords** (98 of 100 characters):
`assistant,personal,self-hosted,server,memory,journal,diary,notes,calendar,brief,voice,wiki,private`

**Support URL:** `https://github.com/gi-os/june/blob/main/docs/support.md` (see "Policy pages" for a nicer address)

**Marketing URL:** `https://github.com/gi-os/june`

**Privacy policy URL:** `https://github.com/gi-os/june/blob/main/docs/privacy.md`

**Copyright:** `2026` followed by the name you enrolled under.

**What's new** (first version): `First release.`

### Review notes

```text
June is a personal assistant that runs on a server the user sets up at home. The app talks only to that server. We don't run one, so there is no account, sign-in or demo login to give you.

To look at the app without a server: open June, and tap "Look around". The app starts with sample (made-up) data, and every screen works with it: Today, Days, Chat (send a message and June replies with sample answers), Map and Learned. On Today, tap the gear for Settings. "Connect your June" there links to the setup guide, and "Use sample data" turns the sample data on and off.

The app asks for no permission when it opens. It asks for Calendar, Reminders, Contacts, Photos or Location only when the user connects that source to their server, for the Microphone and Speech Recognition only when they start a call or record a meeting, and for Face ID only when they approve a payment.

App Transport Security: we set NSAllowsArbitraryLoads on purpose. Users type the address of their own server, which is often a plain-http address on their home network or on Tailscale (encrypted by WireGuard). iOS lets private addresses and .local names through without a setting, but it blocks Tailscale's 100.x addresses and its ts.net names, and ATS exceptions can't name an address range, so there is no narrower setting that works. The app enforces the rule itself on every request: plain http only for private network and Tailscale addresses, https for everything else.

Background audio is used only while a call with June or a meeting recording is running, so it continues when the screen locks.

Encryption: only the system's HTTPS and TLS, and the Keychain. No account to delete: the app has no accounts.
```

## ATS, and why arbitrary loads stay

June connects to a server the user enters, often by plain http on a home network or Tailscale, so `NSAllowsArbitraryLoads` is set. A narrower setting was tried first. On iOS 26, four Info.plist settings were checked against a set of addresses, with a small test tool run in the simulator (ATS blocks a request with error -1022):

| Address | No setting | `NSAllowsLocalNetworking` | + exception for `ts.net` | `NSAllowsArbitraryLoads` |
|---|---|---|---|---|
| localhost, `10.x`, `172.16.x`, `192.168.x`, `.local`, single-word names | allowed | allowed | allowed | allowed |
| Tailscale `*.ts.net` names | blocked | blocked | allowed | allowed |
| Tailscale `100.x` addresses | blocked | blocked | **blocked** | allowed |
| Public names and addresses over http | blocked | blocked | blocked | allowed |

Two things follow:

1. `NSAllowsLocalNetworking` adds nothing, because private addresses already pass.
2. Only arbitrary loads lets a raw Tailscale `100.x` address in, since ATS exceptions take names, not ranges. The server prints a pairing link with the address it listens on by default, which is often one of those. A narrower setting would break pairing for them.

What keeps it safe: `HTTPJuneAPI` refuses plain http to anything that isn't a private address, a Tailscale address or a `.local` or single-word name, and `PairingLink` applies the same rule to links. Everything else needs https. Tests for both are in `JuneTests`. The review notes above are the justification to give App Review.

If you ever want to drop arbitrary loads, the price is that raw `100.x` addresses stop working: people would use the `ts.net` name or `tailscale serve` (https). Then use only the `ts.net` exception.

## Privacy

**Privacy manifest** (`ios/June/PrivacyInfo.xcprivacy`):

- No tracking and no tracking domains.
- Collected data: none declared. Apple counts data as collected when it leaves the phone for you or a partner of yours. The app sends data only to the server its user runs, and you never receive it. If that server runs June on Claude, the server sends what June reads to answer the user to Anthropic, and the app says so in Settings.
- Required-reason APIs the code uses:
  - User defaults, reason `CA92.1`: the app's own settings (server address, which tabs, place names).
  - System boot time, reason `35F9.1`: `ProcessInfo.systemUptime` times the gaps in a call.
- Searched and not used: file timestamps, disk space, and active keyboard APIs. (`creationDate` in the code is a photo or reminder date, which isn't a file timestamp.)
- There are no third-party SDKs, so there are no other manifests to add.

**App Privacy answers** in App Store Connect: Data Not Collected, with no tracking. If this ever changes (analytics, crash reporting, a server you host for other people), so do these answers.

**Permissions**, in `ios/project.yml`, each written to say what it is for:

| Permission | Text | Used by |
|---|---|---|
| Calendars | June reads your calendar and sends it to your June server, to fill in your days and prepare for meetings. | Source "Calendar" |
| Reminders | June reads your reminders and sends them to your June server, to keep track of what you promised. | Source "Reminders" |
| Contacts | June reads your contacts and sends them to your June server, so it knows who people are. | Source "Contacts" |
| Photos | June reads the date and place of your photos, not the pictures, to fill in your days. | Source "Photos" |
| Location (when in use) | June notes where you are when it syncs, to fill in your days. | Source "Location" |
| Microphone | June listens during calls and when you record a meeting. | Calls, meeting recording |
| Speech recognition | June turns what you say into text on your phone during calls. | Calls (on-device) |
| Camera | June uses the camera when you take a photo to show it. | Chat photo |
| Face ID | June asks for Face ID or Touch ID before approving anything that costs money. | Approving a payment |
| Local network | June talks to your home server on this network. | Reaching the server |

The app asks for none of these when it opens, and never in sample mode.

## Screenshots

```bash
ios/screenshots.sh
```

It starts its own simulators, runs the app on sample data, and saves seven screens per device into `ios/screenshots/<device>/`. Upload these:

| Folder | Pixels | Needed for |
|---|---|---|
| `iphone-6.3` | 1206 x 2622 | iPhone: the one size App Store Connect requires. It scales this down for smaller iPhones |
| `iphone-6.9` | 1320 x 2868 | iPhone, the larger size. Optional, and sharper on the biggest phones |
| `ipad-13` | 2752 x 2064 (landscape) | iPad: required, because the app runs on iPad |

These sizes come from Apple's [screenshot specifications](https://developer.apple.com/help/app-store-connect/reference/app-information/screenshot-specifications/) as of December 2026: at least 1 and up to 10 per size, PNG or JPEG with no transparency. The older 6.5-inch size (1284 x 2778) is now only needed if you give no larger iPhone size at all. Check the page when you upload, since Apple changes these. The script flattens any transparency.

## Policy pages

`docs/privacy.md` and `docs/support.md` already work at their GitHub addresses, which is what the listing above uses. For tidier addresses, turn on GitHub Pages:

1. The repository > Settings > Pages > Build and deployment > Deploy from a branch > `main`, folder `/docs`.
2. After a minute the pages are at `https://gi-os.github.io/june/privacy` and `https://gi-os.github.io/june/support`.
3. Put those in App Store Connect, and change `AppLinks` in `ios/June/App/AppLinks.swift` to match.

Pages publishes the whole `docs` folder, which is public in the repository already.

## For each new release

1. Change `MARKETING_VERSION` in `ios/Config/June.xcconfig` if it's a new store version, and commit.
2. Run the checks in `AGENTS.md`, then `ios/release.sh`.
3. TestFlight it. Then, in App Store Connect, pick the build for the version, write What's New, and submit.
4. Run `ios/screenshots.sh` again if the screens changed.
