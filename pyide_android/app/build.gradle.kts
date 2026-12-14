plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.chaquo.python")
}

android {
    namespace = "com.pypocket.ide"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.pypocket.ide"
        minSdk = 26
        targetSdk = 35
        versionCode = 3
        versionName = "3.0"

        ndk {
            // Galaxy S26 (and every modern phone) is 64-bit ARM. Shipping one ABI
            // keeps the APK roughly half the size of a multi-ABI build.
            abiFilters += listOf("arm64-v8a")
        }
    }

    signingConfigs {
        // A fixed, committed debug key: every build (CI or local) gets the same
        // signature, so a new APK installs over the old one and your scripts are
        // kept. Throwaway key for a personal sideloaded app; never use for Play.
        getByName("debug") {
            storeFile = file("pypocket-debug.keystore")
            storePassword = "android"
            keyAlias = "androiddebugkey"
            keyPassword = "android"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

chaquopy {
    defaultConfig {
        // 3.10 is the only Python version for which Chaquopy publishes an
        // Android scikit-learn wheel, so the whole stack is pinned to it.
        version = "3.10"

        // The build machine needs Python 3.10 too (Chaquopy runs pip with it).
        // It's found on PATH automatically; to point at a specific one, run e.g.
        //   gradle assembleDebug -PbuildPython=/path/to/python3.10
        (project.findProperty("buildPython") as String?)?.let { buildPython(it) }

        pip {
            // Versions pinned to the newest prebuilt Android (arm64, cp310)
            // wheels so pip never tries to compile anything from source.
            install("numpy==1.23.3")        // scipy 1.8.1 (sklearn dep) needs numpy < 1.25
            install("pandas==2.1.3")
            install("scikit-learn==1.3.2")  // pulls in scipy 1.8.1, joblib, threadpoolctl
            install("matplotlib==3.6.0")
            install("requests")
            install("jedi")                 // pure-Python engine behind editor code suggestions
            // VS Code-style Python tooling (all pure Python):
            install("pyflakes==3.2.0")      // live Problems (unused imports, undefined names…)
            install("autopep8==2.3.2")      // Format Document
            install("pytest==8.3.5")        // Run tests / `pytest` in the terminal
        }
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.12.01")
    implementation(composeBom)

    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.7")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")

    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
}
