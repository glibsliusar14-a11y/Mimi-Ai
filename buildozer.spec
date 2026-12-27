[app]

title = Mimi AI
package.name = mimiai
package.domain = org.mimiai

source.dir = .
source.include_exts = py,png,jpg,jpeg,kv,atlas,json,ttf

version = 1.5

# Required Python & Android libraries (including certifi/openssl for HTTPS API calls)
requirements = python3,kivy==2.3.0,requests,urllib3,charset-normalizer,idna,certifi,openssl

# App icon & splash screen (auto-generated from mimi_logo.jpg in GitHub Actions)
icon.filename = %(source.dir)s/icon.png
presplash.filename = %(source.dir)s/presplash.png
presplash.color = #100805

orientation = portrait
fullscreen = 0

# Android SDK/NDK configuration
android.permissions = INTERNET,ACCESS_NETWORK_STATE,READ_MEDIA_IMAGES,READ_EXTERNAL_STORAGE
android.api = 34
android.minapi = 24
android.archs = arm64-v8a
android.accept_sdk_license = True
android.allow_backup = True
android.numeric_version = 15

p4a.branch = v2024.01.21

[buildozer]
log_level = 2
warn_on_root = 0
