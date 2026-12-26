plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// App version: bump both for each release; CI tags it app-v<appVersionName> (the update check reads the last number).
// Up to 1.0.3 the version was the CI run number; fixed numbers since 1.0.4.
val appVersionCode = 4
val appVersionName = "1.0.4"
// Release keystore comes from the signing worker (GitHub OIDC) in CI; never in the repo.
val ksPath: String? = System.getenv("NA_KEYSTORE")
val hasKs = ksPath != null && file(ksPath).exists()

android {
    namespace = "ir.shahab.newsassistant"
    compileSdk = 35

    defaultConfig {
        applicationId = "ir.shahab.newsassistant"
        minSdk = 24
        targetSdk = 35
        versionCode = appVersionCode
        versionName = appVersionName
    }

    signingConfigs {
        create("release") {
            if (hasKs) {
                storeFile = file(ksPath!!)
                storeType = "pkcs12"
                storePassword = System.getenv("NA_STORE_PASS")
                keyAlias = System.getenv("NA_KEY_ALIAS")
                keyPassword = System.getenv("NA_KEY_PASS")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (hasKs) signingConfig = signingConfigs.getByName("release")
        }
    }
    buildFeatures { buildConfig = true }
    lint {
        checkReleaseBuilds = false
        abortOnError = false
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-ktx:1.9.3")
    implementation("androidx.webkit:webkit:1.12.1")
    implementation("androidx.work:work-runtime-ktx:2.9.1")
    testImplementation("junit:junit:4.13.2")
}
