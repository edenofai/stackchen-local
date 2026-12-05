# Check the compiler inputs, including the separately patched XiaoZhi dependency.
# Watch both files so an incremental Ninja build repeats the checks after an edit.
function(saga_voice_function path signature output)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${path}")
    file(READ "${path}" source)
    string(FIND "${source}" "${signature}" start)
    if(start EQUAL -1)
        message(FATAL_ERROR "Saga voice check could not find ${signature} in ${path}")
    endif()
    string(SUBSTRING "${source}" ${start} -1 body)
    string(FIND "${body}" "\n}" stop)
    string(SUBSTRING "${body}" 0 ${stop} body)
    string(REGEX REPLACE "/\\*([^*]|\\*+[^*/])*\\*+/" "" body "${body}")
    string(REGEX REPLACE "//[^\n]*" "" body "${body}")
    string(REGEX REPLACE "[ \t\r\n]+" "" body "${body}")
    set(${output} "${body}" PARENT_SCOPE)
endfunction()

saga_voice_function("${XIAOZHI_MAIN_DIR}/audio/audio_service.cc" "void AudioService::Start()" audio_start)
if(NOT audio_start MATCHES "\"opus_codec\",[^,]+,this,4,&opus_codec_task_handle_\\)")
    message(FATAL_ERROR "Saga requires Opus task priority 4. Check the applied XiaoZhi patch.")
endif()

saga_voice_function("${CMAKE_CURRENT_LIST_DIR}/stackchan/motion/servo.cpp" "void Servo::update()" servo_update)
set(release [=[else if (_auto_torque_release_enabled && now - _last_torque_check_tick >= 250) {
    _last_torque_check_tick = now;
    if (getTorqueEnabled() && !isMoving()) {
        setTorqueEnabled(false);
    }
}]=])
string(REGEX REPLACE "[ \t\r\n]+" "" release "${release}")
string(FIND "${servo_update}" "${release}" index)
if(index EQUAL -1)
    message(FATAL_ERROR "Saga requires bounded idle servo polling and a torque check before a motion read.")
endif()
