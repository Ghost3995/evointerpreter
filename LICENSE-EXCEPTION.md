# Additional permission under GNU GPL version 3 section 7

Copyright (C) 2026 Ghost3995

EvoInterpreter (譯活) is licensed under the GNU General Public License version 3 (see [LICENSE](LICENSE)).

If you modify this program, or any covered work, by linking or combining it with any of the libraries below, or with
modified versions of them, containing parts covered by the terms named beside them, the licensors of this program grant
you additional permission to convey the resulting work. The Corresponding Source for a non-source form of such a
combination does not need to include the source code of those libraries, and those libraries stay under their own terms;
nothing here places them under the GNU General Public License. Their own terms do not permit reverse engineering,
decompiling or disassembling them.

- NVIDIA CUDA runtime libraries (cuBLAS, cuDNN, the CUDA driver interface): NVIDIA Software License Agreement.
- Intel OpenMP Runtime Library: Intel End User License Agreement for Developer Tools.
- Intel oneAPI Math Kernel Library: Intel Simplified Software License.

## Where these libraries are

- **In the installer**, as parts of the CTranslate2 package: `cudnn64_9.dll` (the small cuDNN loader, about 0.3 MB),
  `libiomp5md.dll` (Intel OpenMP) and `ctranslate2.dll`, which contains Intel oneMKL. Their licence texts are in
  `_internal\app\licenses`.
- **Downloaded only when the user asks for GPU acceleration**, from NVIDIA's own packages on PyPI: cuBLAS and the other
  cuDNN files (about 594 MB).
- None of them is in this source repository.
