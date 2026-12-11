# Boursek Android Native 0.6.4

Repository-ready Android project: Kotlin/Jetpack Compose interface, embedded Python 3.13 via Chaquopy, local SQLite DataCore, direct BRS/TSETMC/Codal/IME API access, encrypted API-key storage with Android Keystore, and one GitHub Actions workflow to build a Debug APK.

## Build APK with GitHub

1. Create a new **empty private** GitHub repository.
2. Extract this project ZIP and copy **all contents** (including the hidden `.github` folder) into the repository root using GitHub Desktop.
3. Commit and push to `main`.
4. Open **Actions → Boursek Android Native 0.6.4 - Build APK**.
5. After a successful run, download `Boursek-Android-Native-0.6.4-debug` from Artifacts.

Read `GITHUB_UPLOAD_GUIDE_FA.md` before the first build. For stable app updates, configure a persistent signing keystore **before installing your first APK**. Never commit BRS/Fundai API keys, keystores, database files, or backups.

`app/build.gradle.kts` uses the typed Kotlin `compilerOptions` DSL. The build workflow uses Java 17, Python 3.13, Android SDK 36 and Gradle 8.14.4.
