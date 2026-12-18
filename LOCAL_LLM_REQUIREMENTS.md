# System requirements for local CAPTCHA image analysis

Prepared 15 December 2026 for this project's existing capture and model preview tools. Assumes one browser session and one image request at a time, with the application and model running on the same computer.

**Recommended specification:** Windows 11 64-bit, a modern 8-core CPU, 32 GB system RAM, an NVIDIA GPU with 16 GB dedicated VRAM, and at least 60 GB free SSD space. This recommendation assumes a quantized GLM-4.6V-Flash model. For full BF16 inference, plan for 64 GB RAM and 32 GB VRAM instead. These are planning estimates, subject to validation with the selected runtime.

Lower VRAM and smaller vision models are valid alternatives. The 16 GB recommendation provides headroom for the currently selected 9B model; it is not a universal minimum for image analysis. This project has not yet established that a 9B model is necessary for acceptable accuracy.

**Hardware requirements**

| Component | Starting point for evaluation | Recommended for regular use |
|---|---|---|
| Operating system | Windows 11 64-bit | Windows 11 64-bit; WSL2 if using vLLM |
| CPU | Modern 6-core x64 processor | Modern 8-core or better processor |
| System RAM | 32 GB | 32 GB for quantized inference; 64 GB for BF16 or additional workloads |
| GPU | NVIDIA GPU with 12 GB dedicated VRAM; quantized model, short context, one request | NVIDIA GPU with 16 GB VRAM for quantized inference; 32 GB for BF16 |
| Free storage | 40 GB on SSD for a quantized setup | 60 GB; allow 100 GB for BF16, WSL images, caches and spare model copies |
| Network | Internet for installation, model downloads and live browser access | Stable internet for browser work; model requests stay on localhost |
| Power and cooling | Power supply rated for the installed GPU | Sustained GPU cooling and mains power during runs |

GPU memory (VRAM) and system RAM are separate requirements. The estimates allow for the model, vision processing, context cache, runtime overhead and the browser. Actual usage changes with quantization, image resolution, context length and concurrency. A 12 GB GPU is an evaluation target, not a guaranteed fit for every runtime. CPU-only execution is possible with a compatible runtime, but should be timed before relying on it within this application's request timeout.

**Why lower VRAM can become a problem**

VRAM must hold more than the downloaded model file: vision components, temporary computation buffers and the attention cache also need space. Windows and the browser can consume some GPU memory too. For this project's listed Q4_K_M file, 6.17 GB of weights alone leaves limited room on an 8 GB card. Whether the full workload fits must be measured with the complete vision model and chosen runtime.

When memory is insufficient, the runtime can fail with an out-of-memory error, or, if supported and configured, use system RAM and the CPU. Some runtimes compute selected layers on the CPU; others move weights between RAM and GPU memory. CPU computation and transfers over PCIe add time. RAM increases capacity but does not provide the same performance as keeping the workload on the GPU. Hugging Face documents these mechanisms and their overhead in its [offloading guide](https://huggingface.co/docs/accelerate/concept_guides/big_model_inference).

The available options are to use a smaller model, use a supported lower-precision quantization, reduce context or image processing requirements, or accept offloading. More aggressive quantization and lower image resolution can affect recognition accuracy. Reducing image detail specifically risks losing small or partially visible objects.

**How much latency does lower VRAM add?**

There is no fixed conversion such as "halving VRAM doubles latency." VRAM is capacity; GPU compute, memory bandwidth, runtime and workload determine speed. A lower-VRAM GPU can still be faster if the entire workload fits and its hardware is faster.

| Situation | Expected effect |
|---|---|
| Same model and settings still fit entirely on the GPU | No required slowdown due to capacity alone; compare the actual GPUs |
| A smaller quantization makes the workload fit | Speed can improve or worsen depending on kernels; evaluate accuracy too |
| Part of the workload uses CPU/RAM offloading | Additional compute and/or transfer time; potentially a substantial slowdown |
| The runtime cannot offload and the workload does not fit | Request fails instead of returning more slowly |

The following numbers are hypothetical arithmetic examples, not measurements or predictions for a particular GPU. Suppose a warmed-up, fully GPU-resident request takes 5 seconds. Ignoring additional transfer overhead, a simple estimate is `new time = 5 seconds x [(1 - f) + f x r]`, where `f` is the fraction of original execution time affected by offloading and `r` is that portion's slowdown. The fraction refers to execution time, not the percentage of weights moved.

| Assumed offloading effect | Example total time | Increase from 5 seconds |
|---|---|---|
| 25% of execution becomes 5 times slower | 10 seconds | +5 seconds; 2 times total latency |
| 50% becomes 10 times slower | 27.5 seconds | +22.5 seconds; 5.5 times total latency |
| All execution becomes 10 times slower | 50 seconds | +45 seconds; 10 times total latency |

Actual requests also include image encoding, prompt processing, generated tokens and any queueing. Cold model loading adds a separate cost. A short visible answer can still take time if the model generates internal reasoning tokens. Measure full request latency rather than estimating it only from output tokens per second. This client's current HTTP timeout is 120 seconds.

**Can we use a model with fewer billion parameters?**

Yes. A smaller vision-language model is a reasonable budget option to evaluate. For example, [Qwen3-VL-2B-Instruct](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct) and [Qwen3-VL-4B-Instruct](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct) both accept images. These are candidates, not models already validated by this project. A quantized 4B model on an 8 GB GPU is a reasonable first evaluation target; its complete memory footprint still depends on the runtime and settings.

For intuition, idealized weight storage is `parameter count x bits per weight / 8`: at 4 bits, 2B parameters require about 1 GB, 4B about 2 GB and 9B about 4.5 GB. These figures exclude quantization metadata, higher-precision tensors, vision components and runtime memory; advertised parameter counts may describe different portions of a multimodal model. They are not download-size or VRAM guarantees.

The tradeoff to test is recognition accuracy: small, blurred, occluded or boundary-crossing objects and mapping them to the correct tile numbers. A smaller model may make more mistakes, but parameter count alone does not establish that: architecture, training, image resolution and quantization matter. There is no project benchmark showing GLM-4.6V-Flash outperforms these candidates on the saved captures. A smaller model that fits on the GPU may also be faster than a larger model that needs offloading.

To switch models, load a vision-compatible server and update the client's hardcoded `MODEL` identifier to the actual model served. Evaluate its prompt and response behavior. Using a GLM alias for a different model would obscure which model produced the recorded results.

**How to choose the cheapest acceptable setup**

Compare a quantized 2B or 4B vision model with the current quantized 9B model on the same manually labeled saved images. Start with at least 100 varied grids for screening, including small objects and images with no matches. This is an initial comparison, not proof of production reliability.

Record exact-grid accuracy (all selected tiles correct), false selections, missed tiles, invalid responses, peak RAM/VRAM, and median and 95th-percentile request time. Measure cold starts separately from warmed-up requests. Hold image inputs, context and generation limits consistent where supported, and record any model-specific differences. For a future browser integration, also measure total time and model calls per successful challenge: faster individual predictions can be offset by additional rounds or failures.

Choose a smaller model if it meets the agreed accuracy and latency targets. Increase VRAM when the desired model fails to fit or measured offloading delays exceed those targets. The current recommendation does not establish a need to buy a 16 GB GPU before trying a smaller model.

**Model and inference software**

The current client requests `GLM-4.6V-Flash`. This is a 9B vision-language model designed for local deployment. The model server must support image input; a text-only LLM cannot process the saved grid. See the [official model card](https://huggingface.co/zai-org/GLM-4.6V-Flash).

For a smaller memory footprint, use a supported quantized build. The community GGUF release lists Q4_K_M at approximately 6.17 GB and Q8_0 at 10 GB, versus 18.81 GB for BF16. These are file sizes, not total inference memory requirements. See the [GGUF model card](https://huggingface.co/bartowski/zai-org_GLM-4.6V-Flash-GGUF).

Choose one inference runtime:

- **Native Windows:** a current llama.cpp build, directly or through LM Studio, with verified support for this model's vision architecture and quantization. Include the matching vision projector/encoder assets required by the model package. The [GGUF publisher identifies llama.cpp and LM Studio as supported options](https://huggingface.co/bartowski/zai-org_GLM-4.6V-Flash-GGUF).
- **vLLM:** run the model server in a separate Linux environment under WSL2, while keeping the browser app and OCR on Windows. Use a model-compatible release and its matching GPU dependencies. vLLM documents Linux as its platform and WSL as the route for Windows in its [installation requirements](https://docs.vllm.ai/en/stable/getting_started/installation/gpu/).

Install the GPU driver supported by the chosen runtime. A standalone CUDA toolkit is needed only if that installation or build requires it. Keep the model server's Python environment separate from this app's environment.

**Application prerequisites**

- Python 3.10 or newer; Python 3.12 is a suitable project target.
- `uv` and the dependencies in `pyproject.toml`, installed with `uv sync`.
- Google Chrome for the default browser configuration, or Playwright Chromium when explicitly configured.
- A persistent browser profile with the required website sign-in.
- Windows PowerShell (`powershell.exe`), Windows Runtime OCR, and the English (`en-US`) OCR language capability. The existing capture processor uses these to crop images and read instructions; it currently requires Windows.
- Write access to `data/` and `profiles/`.
- The capture preview page at `data/captcha/youtube/index.html`. This file is currently inside a git-ignored directory, so a fresh checkout needs it supplied separately or moved into tracked application assets.

The app dashboard defaults to `http://127.0.0.1:8765`; the same application serves capture preview at `http://127.0.0.1:8765/captures`.

**Local model connection requirements**

The model server must accept `POST /v1/chat/completions` with text and a base64 PNG in an `image_url` data URL, and return text in `choices[0].message.content`. Serve the model under the exact alias `GLM-4.6V-Flash`, or update the client's hardcoded model identifier to match the server.

Enter the local API base URL in the preview form, such as `http://127.0.0.1:8000/v1` for a server configured on port 8000. The client appends `/chat/completions`. Its present default points to RunPod, so it must be replaced to keep image inference on this computer. Supply an API key only if the local server requires one. Bind the model server to loopback for this setup and ensure proxy settings bypass localhost.

The client has a 120-second HTTP timeout. Benchmark model loading and image inference against that limit; keep the model loaded between requests if cold starts are too slow. Begin with one request at a time and a modest context window, then increase capacity only after measuring RAM, VRAM and response time.

**Current implementation limits**

The preview tool already sends saved images and instructions to a compatible model endpoint and displays the response. It does not apply that response to the live browser. The automatic browser solver currently supports `none` and `2captcha`; there is no implemented local-LLM provider setting. Local inference does not require a paid CAPTCHA account, but connecting its results to the automatic browser workflow requires additional development.

The preview prompt currently assumes a 3x3 grid, and its object label comes from the second line of the OCR text file. Supporting 4x4 grids and varying instruction layouts requires changes before those inputs can be handled reliably.

**Acceptance checks before regular use**

1. Confirm that a captured screenshot produces both a readable `_grid.png` and its matching `_instructions.txt`.
2. Load the chosen model with its vision components and confirm that the server accepts the client's exact image request and model identifier.
3. Analyze saved samples through the preview page; compare responses with manually labeled examples and record response time, peak RAM and VRAM.
4. Verify that repeated requests complete within 120 seconds without memory errors, and confirm that the configured inference endpoint is local.

Hardware sizing and model compatibility have been researched, but this document does not certify a benchmarked machine or guarantee CAPTCHA recognition accuracy.
