# مشخصات ساخت — Boursek Android Native 0.6.4

- Android application version: 0.6.4 (versionCode 64)
- Android Gradle Plugin: 8.13.2
- Gradle: 8.14.4
- Kotlin Android / Compose plugin: 2.4.21
- Kotlin JVM target: `compilerOptions.jvmTarget = JvmTarget.JVM_17` (typed DSL)
- Chaquopy: 17.2.0
- Embedded Python: 3.13
- Java: 17
- compileSdk: 36؛ Build Tools: 36.0.0
- minSdk: 24؛ targetSdk: 35
- GitHub Actions: checkout v7، setup-java v6، setup-python v7، setup-android v4، setup-gradle v6، upload-artifact v7
- Gradle remote cache: disabled for the clean reproducible build; build still downloads its dependencies from configured repositories.
- APK artifact: `Boursek-Android-Native-0.6.4-debug`
- Signing: ephemeral runner Debug key by default; optional persistent PKCS12 keystore via four repository Secrets.
- API access: direct from Android to BrsApi; no VPS required for API calls.
- API integration feature baseline: 0.6.3; BRS services and storage adapters remain included.

The full Android compile cannot be claimed as passed until the GitHub Actions workflow completes successfully. The Python source compilation and 44 Python unit tests were rerun locally for this package and passed.
