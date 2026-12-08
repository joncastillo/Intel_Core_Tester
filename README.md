# Intel_Core_Tester

A per-core stability tester for 13th and 14th Gen Intel Core desktop
processors. It runs a fixed workload on each core in turn and records any
crash, hang or incorrect result against the core that produced it.

The tool serves two purposes: identifying BIOS settings that restore
stability, typically by lowering the ratio of a failing core or disabling it,
and producing documented evidence for an Intel warranty claim.

Affected processors, mainly the i7 and i9 K-series, can degrade over time.
Intel attributes this to a clock circuit in each core that ages faster under
elevated voltage and temperature, which raises the voltage the core needs to
operate reliably. Microcode updates 0x125, 0x129 and 0x12B prevent further
degradation but do not reverse existing damage. Intel has extended the
warranty on these processors by two years, and several class action lawsuits
have been filed (see Articles).

Degraded processors often pass all-core stress tests, because the cores run
at lower clocks when all of them are loaded. Faults appear when a single core
boosts to its maximum frequency. On the i9-14900K used during development,
15,000 all-core compile runs completed without error, while single-core
testing found one core failing roughly one run in nine.

Requirements: Windows 10 or 11 and Python 3.9 or later. No additional
packages are needed.


## Affected Processors

The 24 desktop models Intel covers with the two-year extended warranty:

| | 13th Gen | 14th Gen |
|---|---|---|
| Core i9 | 13900KS, 13900K, 13900KF, 13900F, 13900 | 14900KS, 14900K, 14900KF, 14900F, 14900 |
| Core i7 | 13700K, 13700KF, 13790F, 13700F, 13700 | 14700K, 14700KF, 14790F, 14700F, 14700 |
| Core i5 | 13600K, 13600KF | 14600K, 14600KF |

Laptop chips and the other Core i5 models are not on Intel's list.


## Usage

```
python coretest.py
```

Save open work and close other applications before starting; an unstable
processor may crash the system. A run with the default settings takes about
one hour. After a crash, the test resumes automatically about a minute after
logon. Running the command again also resumes an unfinished test.

Results are written to the session folder shown at the end of the run:

- `report.txt`: findings and recommended BIOS changes.
- `intel-support-report.txt`: a summary for an Intel warranty claim. Add the
  batch (FPO) and serial (ATPO) numbers from the processor box before
  submitting it.

Running the test again after a BIOS change produces a report that compares
each core with the previous run.

Options:

- `--pcores-only`: test only the P-cores in the single-core phase
  (considerably faster)
- `--rounds N`: number of single-core rounds (default 50)
- `--parallel-minutes N`: length of the all-core phase in minutes (default 10;
  0 skips it)
- `--new`: start a new test instead of resuming an unfinished one


## Test Steps

1. Records the processor, motherboard, BIOS version, memory speed and recent
   blue screens, and measures the highest clock each core reaches on its own
   to detect any frequency limit set in the BIOS.
2. Runs the workload on all cores at once for 10 minutes.
3. Runs the workload on one core at a time, 50 rounds across all cores. A
   core running alone boosts higher than under an all-core load, which is
   where degraded cores typically fail.
4. Checks every result. The workload produces identical output on every
   healthy core, so a run fails if it crashes, hangs, or produces different
   output.
5. Recovers from system crashes. After a blue screen, the test resumes at the
   next logon and attributes the crash to the core under test. A core is
   skipped after two blue screens, and the test stops after three.
6. Flags a core only when its failure rate is clearly higher than that of the
   other cores, so an isolated error does not implicate a healthy core.
7. Writes `report.txt` and `intel-support-report.txt`.
8. On later runs, compares each core with the previous result, showing how
   failures and clock speeds changed after a BIOS adjustment.

To test with a specific program instead of the built-in workload, use
`--workload cmd --cmd "<command>"` (see `python coretest.py run --help`).
Unit tests: `python -m unittest test_coretest`.

This project is not affiliated with Intel. A clean result means this workload
found no fault; it does not guarantee that the processor is healthy.


## Articles

- Tom's Hardware, Alderon Games reports a near 100% crash rate on 13th/14th Gen:
  https://www.tomshardware.com/pc-components/cpus/game-publisher-claims-100-crash-rate-with-intel-cpus-alderon-games-says-company-sells-defective-13th-and-14th-gen-chips
- PC Gamer, Alderon moves its servers to AMD:
  https://pcgamer.com/hardware/processors/dino-survival-game-developer-is-switching-all-its-servers-to-amd-which-experience-100-times-fewer-crashes-compared-to-intel-because-its-only-a-matter-of-time-before-affected-cpus-fail
- The Register, Level1Techs crash data:
  https://www.theregister.com/on-prem/2024/07/13/intel-accused-of-selling-defective-raptor-lake-cpus/1314415
- HotHardware, Level1Techs and Gamers Nexus investigations:
  https://hothardware.com/news/intel-defective-cpu-investigation
- Intel, root cause statement:
  https://community.intel.com/t5/Blogs/Tech-Innovation/Client/Intel-Core-13th-and-14th-Gen-Desktop-Instability-Root-Cause/post/1633239
- Tom's Hardware, Intel finds the root cause:
  https://www.tomshardware.com/pc-components/cpus/intel-finds-root-cause-of-cpu-crashing-and-instability-errors-prepares-new-and-final-microcode-update
- The Register, microcode 0x12B:
  https://www.theregister.com/2024/09/26/intel_0x12b_raptor_lake/
- Intel, warranty policy with the list of extended-warranty processors:
  https://www.intel.com/content/www/us/en/support/articles/000024255/processors.html
- Tom's Hardware, extended warranty details:
  https://www.tomshardware.com/pc-components/cpus/intel-releases-extended-warranty-details-for-13th-and-14th-gen-chips-list-includes-core-i5-i7-and-i9-processors
- The Register, class action filed August 2024 in San Jose:
  https://www.theregister.com/2024/08/01/intel_raptor_lake_lawsuit/
- AboutLawsuits.com, details of the August 2024 class action:
  https://www.aboutlawsuits.com/intel-raptor-lake-class-action-lawsuit-core-13th-and-14th-generation-processors-defective/
- TechSpot, class action filed November 2024:
  https://www.techspot.com/news/105470-intel-sued-over-instability-issues-raptor-lake-cpus.html
- The Register, November 2024 lawsuit over the voltage defect:
  https://www.theregister.com/on-prem/2024/11/06/intel-faces-lawsuit-over-raptor-lake-voltage-issues/422771
- OpenClassActions, consolidated case in Delaware (1:24-cv-01258):
  https://openclassactions.com/lawsuits/product-liability/intel-raptor-lake-processor-instability-class-action-lawsuit.php
