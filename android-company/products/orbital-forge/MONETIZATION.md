# Monetization — Orbital Forge

Implemented as safe placeholders only. No ad keys in code. No fake clicks,
no misleading ads, policy-compliant placements:
- Banner: bottom placeholder div (#banner). Production: AdMob banner.
- Rewarded: "Bonus" button. Production: grant coins ONLY in the AdMob
  reward callback via window.AdMobBridge.showRewarded(cb). Demo build
  grants a labeled demo bonus because no ad unit exists.
- Interstitial: hook every 60 moves, no-op without AdMobBridge. Production:
  cap frequency, never during active swipe, never on app open repeatedly.
- IAP (planned): Remove Ads + permanent 2x forge. Needs Play Console
  product setup by Eli.
Needed from Eli: AdMob account, app ID, banner/rewarded/interstitial unit
IDs, and approval before any live ad configuration.
