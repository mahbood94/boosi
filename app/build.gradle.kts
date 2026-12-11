import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.chaquo.python")
}

val boursekKeystoreFile = System.getenv("BOURSEK_KEYSTORE_FILE")
val boursekStorePassword = System.getenv("BOURSEK_STORE_PASSWORD")
val boursekKeyAlias = System.getenv("BOURSEK_KEY_ALIAS")
val boursekKeyPassword = System.getenv("BOURSEK_KEY_PASSWORD")
val hasStableDebugSigning = listOf(
    boursekKeystoreFile, boursekStorePassword, boursekKeyAlias, boursekKeyPassword
).all { !it.isNullOrBlank() }

android {
    namespace = "ir.boursek.mobile"
    compileSdk = 36

    defaultConfig {
        applicationId = "ir.boursek.mobile"
        minSdk = 24
        targetSdk = 35
        versionCode = 64
        versionName = "0.6.4"
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
    }

    signingConfigs {
        if (hasStableDebugSigning) {
            create("stableDebug") {
                storeFile = file(boursekKeystoreFile!!)
                storePassword = boursekStorePassword!!
                keyAlias = boursekKeyAlias!!
                keyPassword = boursekKeyPassword!!
                storeType = "PKCS12"
            }
        }
    }

    buildTypes {
        getByName("debug") {
            if (hasStableDebugSigning) {
                signingConfig = signingConfigs.getByName("stableDebug")
            }
        }
    }

    buildFeatures { compose = true }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    packaging {
        resources.excludes += setOf("META-INF/LICENSE*", "META-INF/NOTICE*")
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        // Boursek core uses only the Python standard library.
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.16.0")
    implementation("androidx.activity:activity-compose:1.10.1")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.9.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
    implementation(platform("androidx.compose:compose-bom:2026.09.00"))
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    debugImplementation("androidx.compose.ui:ui-tooling")
}
