# One build file for both targets:
#   Linux   -> yai_harness  (measures the same code path on a normal CPU)
#   Android -> libyoussef_llama.so  (the JNI library inside the APK)
#
#   cmake -S ondevice/native -B build -DLLAMA_DIR=/path/to/llama.cpp
#   cmake --build build -j1
cmake_minimum_required(VERSION 3.18)
project(youssef_ondevice LANGUAGES C CXX)

set(LLAMA_DIR "" CACHE PATH "path to a llama.cpp checkout")
if(NOT LLAMA_DIR)
    message(FATAL_ERROR "pass -DLLAMA_DIR=/path/to/llama.cpp")
endif()

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

# Only the libraries: no examples, no server, no tests, no curl.
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_SERVER OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
set(LLAMA_CURL OFF CACHE BOOL "" FORCE)
set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
set(GGML_BACKEND_DL OFF CACHE BOOL "" FORCE)

add_subdirectory(${LLAMA_DIR} ${CMAKE_BINARY_DIR}/llama.cpp EXCLUDE_FROM_ALL)

add_library(yai_core STATIC llama_bridge.cpp)
target_include_directories(yai_core PUBLIC ${CMAKE_CURRENT_SOURCE_DIR} ${LLAMA_DIR}/include ${LLAMA_DIR}/ggml/include)
target_link_libraries(yai_core PUBLIC llama ggml ggml-base ggml-cpu)

if(ANDROID)
    add_library(youssef_llama SHARED jni_entry.cpp)
    target_link_libraries(youssef_llama PRIVATE yai_core)
    # keep the exported surface to the JNI entry points only
    set_target_properties(youssef_llama PROPERTIES
        LINK_FLAGS "-Wl,--exclude-libs,ALL"
        OUTPUT_NAME "youssef_llama")
else()
    add_executable(yai_harness test_harness.cpp)
    target_link_libraries(yai_harness PRIVATE yai_core)
endif()
