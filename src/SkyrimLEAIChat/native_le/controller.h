#pragma once
// Shared Sentient Creation Engine controller state machine.

#include <string>

namespace sentai {

void ControllerInit();
void ControllerFrame();
std::string ControllerOnSave();
void ControllerOnLoad(const std::string& savedCheckpointId);
void ControllerOnNewGame();

}  // namespace sentai
