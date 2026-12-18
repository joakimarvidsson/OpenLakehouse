# 0040. PyTorch training adapter and GPU training

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0022 (machine learning), point 8 ("CPU only")

## Context
`train_tabular` covers linear models, random forests and gradient boosting (ADR-0022). Teams that use neural
networks, and hosts with NVIDIA GPUs, had no path inside the platform. Managed ML platforms offer GPU clusters with PyTorch
preinstalled. The platform must stay reproducible, keep loading registered models free of arbitrary unpickling, and
keep the default images CPU-only and of reasonable size.

## Decision
1. **A `pytorch-mlp` model family** in `train_tabular`: median imputation, standardisation, a multilayer perceptron
   (`hidden_layers` ≤ 8 of `hidden_units` ≤ 4096, ReLU), Adam on MSE of the standardised target, with `epochs`,
   `batch_size`, `learning_rate`, `weight_decay`, `num_threads` and `device` (`auto`, `cpu`, `cuda`). Unknown or
   out-of-range hyperparameters are refused at submit time like every other family.
2. **Reproducible on CPU**: a seeded generator for shuffling, `torch.manual_seed`, deterministic algorithms and a
   fixed thread count, restored afterwards (they are process-wide). On a GPU training is seeded but not promised to
   be bit-identical. The run records `train_device` (and the GPU name) as an MLflow parameter.
3. **No pickle in the model**: it is logged as an MLflow *model from code*. The model directory holds our
   self-contained `torch_pyfunc.py`, the `state_dict` (loaded with `torch.load(weights_only=True)`) and a JSON file
   with the preprocessing statistics. Serving, batch inference and the MLflow UI load it as any pyfunc model.
4. **torch 2.15.0 CPU wheels** from the PyTorch index (`[[tool.uv.index]] pytorch-cpu`, Linux and Windows; macOS
   uses PyPI's CPU build). PyPI's Linux wheel would pull about 3 GB of CUDA libraries into every image.
5. **GPU training is opt-in**: `./olh gpu enable` checks for the NVIDIA container runtime, rebuilds the api image
   with `OLH_TORCH_INDEX=https://download.pytorch.org/whl/cu132` (the same torch version from the CUDA index; the build
   fails if the result is not a CUDA build) and adds `infra/compose/docker-compose.gpu.yml`, which reserves the GPUs
   (`OLH_GPU_COUNT`, default all) for the services that train: `api` and `dagster-daemon` (whose run workers train
   in the full profile). `GET /api/ml/status` reports what training can use (`compute`: PyTorch, CUDA, device
   names) and the Models page shows it.

## Alternatives considered
- **`mlflow.pytorch.log_model`**: saves the whole module with `torch.save` (pickle); loading would unpickle.
- **A separate CUDA image published next to the CPU one**: doubles the release surface for a minority of hosts and
  multi-GB downloads; building locally on the GPU host is cheap by comparison and needs no registry.
- **PyTorch Lightning / skorch**: more surface for a single regression head; can come later as more families.
- **ONNX export for serving**: another runtime and another conversion step; the state_dict path already avoids pickle.

## Consequences
- The api image grows by about 0.8 GB (CPU torch). The CUDA image is several GB larger and built on the GPU host.
- CUDA images are built and run only on GPU hosts; CI covers the CPU family end to end, the device selection with a
  simulated GPU, the GPU compose override and the build argument, not training on real GPU hardware.
- `num_threads` above 1 makes CPU training faster but is still deterministic only for a fixed value.
