# VKT Android WebView app

- App name: VKT Silks & Sarees
- Package: in.menmozhi.vkt
- Start URL: https://vktsilksandsarees.in/
- Minimum Android: 6.0 (API 23)

## Build
From this directory with JDK 17 and Gradle 8.9:
```bash
gradle assembleRelease
```
The unsigned release APK is generated at:
`app/build/outputs/apk/release/app-release-unsigned.apk`

GitHub Actions uploads this build as the `vkt-apk` artifact. The artifact contains the APK; rename it to `vkt.apk` after download. A distributable Play Store APK should be signed with a private release key outside CI.
