# Simulated Beamline (SIM1) live strip plot specification
---
y-label: CPU Load (%)
series:
- y-data:
  - y: SIM1:IOC_CPU_LOAD
    axis: "y"
    style: "-"
    label: IOC CPU Load
  - y: SIM1:SYS_CPU_LOAD
    style: "-"
    label: System CPU Load
