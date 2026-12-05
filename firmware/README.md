# Build and install Saga firmware

Saga targets the M5Stack StackChan ESP32-S3. Use ESP-IDF 6.1 and run the following commands from `firmware/`. The dependency script installs the component versions in `repos.json`. [ESP-IDF setup](https://docs.espressif.com/projects/esp-idf/en/v6.1/esp32s3/index.html)

```sh
python3 fetch_repos.py
```

For a robot with factory assets installed, add `CONFIG_FLASH_NONE_ASSETS=y` to `sdkconfig.defaults.local`. If you reuse an existing `sdkconfig`, check that `CONFIG_SPIRAM_ALLOW_BSS_SEG_EXTERNAL_MEMORY=y` is enabled.

```sh
idf.py reconfigure
ninja -C build lang_header
idf.py app
python ../tools/verify_saga_image.py build/stack-chan.bin
```

The build checks speech priority and idle servo polling. The image verifier checks the resulting StackChan binary and prints its SHA-256.

## Install on the robot

Back up the flash and identify the active OTA slot. Write the verified `build/stack-chan.bin` to the inactive slot, read it back, and compare those bytes with the same file before selecting that slot for boot. Reboot with the bridge running and open **AI.AGENT** so the robot can confirm the installation. [ESP-IDF OTA tool](https://github.com/espressif/esp-idf/blob/v6.1/components/app_update/otatool.py)

## Run the firmware tests

After fetching dependencies, run the gesture, motion math, lip-sync, and battery tests on your computer.

```sh
cmake -S tests -B build/host-tests
cmake --build build/host-tests
ctest --test-dir build/host-tests --output-on-failure
```
