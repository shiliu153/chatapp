import java.io.FileInputStream
import java.util.Properties

val keystoreProperties = Properties()
val keystorePropertiesFile = rootProject.file("key.properties")
if (keystorePropertiesFile.exists()) {
    keystoreProperties.load(FileInputStream(keystorePropertiesFile))
}

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

android {
    namespace = "com.chatapp.chatapp_app"
    // permission_handler_android 13.x 要求 compileSdk >= 37；Flutter 3.47.2 默认值是 36。
    compileSdk = 37
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        // TODO: Specify your own unique Application ID (https://developer.android.com/studio/build/application-id.html).
        applicationId = "com.chatapp.chatapp_app"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        // Uses the version code from pubspec.yaml. When using split APKs, 1000 * ABI_VERSION
        // is added automatically by Flutter. (https://developer.android.com/studio/build/configure-apk-splits#configure-APK-versions)
        // You can force using the value of versionCode by specifying the `-P force-version-code-ignoring-abi=true`
        // flag during build.
        versionCode = flutter.versionCode
        versionName = flutter.versionName
    }

    signingConfigs {
        // `key.properties` 是 gitignored 的本机发布口令文件:新机器、CI runner、
        // `git worktree` 出来的目录里都没有它。**只在文件存在时**才创建 release 签名配置;
        // 无条件创建会在 Gradle **配置阶段**把 null 强转成 String 而直接崩掉(连
        // `assembleDebug` 都过不去),于是任何没有这个文件的 checkout 都构建不出安卓包。
        if (keystorePropertiesFile.exists()) {
            // 文件在 → 先显式校验四个键是否齐全(#682)。选**配置期硬停**、不选「缺键时
            // 静默回落 debug 签名」:机器上既然有这个文件,意图就是出发布包;缺键说明文件
            // 写错了(手抄漏行、从别处拷了半份、值被清空)。这时悄悄出个 debug 包比崩更糟
            // —— 它会一路走到安装/分发才暴露,而这里当场就把根因点名。
            // 也不能只把 `as String` 换成 `as? String`:null 会一路传进签名配置、更晚才炸,
            // 报出来的仍是看不出根因的 NPE / ClassCastException。
            val requiredSigningKeys = listOf("keyAlias", "keyPassword", "storeFile", "storePassword")
            val missingSigningKeys =
                requiredSigningKeys.filter { keystoreProperties.getProperty(it).isNullOrBlank() }
            if (missingSigningKeys.isNotEmpty()) {
                throw GradleException(
                    """
                    key.properties 存在,但缺少这些键:${missingSigningKeys.joinToString("、") { "`$it`" }}
                    文件: ${keystorePropertiesFile.absolutePath}

                    `key.properties` 是被 .gitignore 排除的本机文件(不在版本库里),只应该出现在
                    「要出发布包的那台机器」上 —— CI runner、新机器、`git worktree` 里都不会有它。
                    它需要且只需要这四个键(storeFile 指向 keystore 文件的路径):
                        keyAlias / keyPassword / storeFile / storePassword

                    怎么办:
                      1) 要出发布包 → 把上面点名的键补进这个文件,再重新构建;
                      2) 不想出发布包 → 把这个文件挪走或删掉,构建会按 #253 回落到 debug 签名,例如:
                           mv app/android/key.properties app/android/key.properties.bak
                         产物能构建、能跑,但它不是发布签名包,不可用于分发/上架。
                    """.trimIndent()
                )
            }
            // 四个键上面已逐一校验过存在且非空,所以 `!!` 不会真抛 —— 它只是把
            // 「校验过了」这件事交给编译器,读起来仍与原来的 `as String` 等价。
            create("release") {
                keyAlias = keystoreProperties.getProperty("keyAlias")!!
                keyPassword = keystoreProperties.getProperty("keyPassword")!!
                storeFile = file(keystoreProperties.getProperty("storeFile")!!)
                storePassword = keystoreProperties.getProperty("storePassword")!!
            }
        }
    }

    buildTypes {
        release {
            // 文件在 → 发布签名(行为与以前完全一致);文件不在 → 回落 debug 签名:
            // 能构建、能跑 `flutter build apk --release`,但产物**不是发布包**,
            // 不可用于分发/上架。真要出发布包,把 key.properties 放回 app/android/。
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}
