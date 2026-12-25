CXX      ?= clang++
CXXFLAGS ?= -std=c++17 -O3 -Wall -Wextra
PY       ?= python3
B        := bin

all: $(B)/thermal_sensors $(B)/cpu_stress $(B)/gpu_stress $(B)/heat3d

$(B)/thermal_sensors: native/thermal_sensors.cpp native/smc_protocol.h | $(B)
	$(CXX) $(CXXFLAGS) $< -o $@ -framework IOKit -framework CoreFoundation
$(B)/cpu_stress: native/cpu_stress.cpp | $(B)
	$(CXX) $(CXXFLAGS) $< -o $@ -pthread
$(B)/gpu_stress: native/gpu_stress.mm | $(B)
	$(CXX) $(CXXFLAGS) -fobjc-arc $< -o $@ -framework Metal -framework Foundation -framework CoreFoundation
$(B)/heat3d: native/heat3d.cpp | $(B)
	$(CXX) $(CXXFLAGS) $< -o $@
$(B)/test_smc: tests/test_smc_protocol.cpp native/smc_protocol.h | $(B)
	$(CXX) $(CXXFLAGS) $< -o $@
$(B):
	mkdir -p $(B)

test: $(B)/test_smc $(B)/cpu_stress $(B)/heat3d
	$(B)/test_smc
	$(PY) -m unittest discover -s tests -v

clean:
	rm -rf $(B)
.PHONY: all test clean
