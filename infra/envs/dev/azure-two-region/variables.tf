variable "subscription_id" {
  description = "Target subscription (pass via TF_VAR_subscription_id; never committed)."
  type        = string
  sensitive   = true
}
variable "rg_a" {
  description = "Pre-created group for site a, rg-acr-pathwatch-a-<yyyymmdd>."
  type        = string
}
variable "rg_b" {
  description = "Pre-created group for site b, rg-acr-pathwatch-b-<yyyymmdd>."
  type        = string
}
variable "operator_cidr" {
  description = "Operator public IPv4 /32, the only SSH source (pass via TF_VAR_operator_cidr)."
  type        = string
  sensitive   = true
}
variable "ssh_public_key_path" {
  description = "Path to the OpenSSH public key installed for the admin user."
  type        = string
}

# Site a: Arm64 D2pls_v5 (2 vCPU / 4 GiB, not burstable) runs h2load, the drill agent and the
# prober. Site b: x86_64 D2als_v7 runs the release pathwatch-proxy and echo backend.
variable "vm_size_a" {
  type    = string
  default = "Standard_D2pls_v5"
}
variable "disk_controller_a" {
  type    = string
  default = "SCSI"
}
variable "image_sku_a" {
  type    = string
  default = "server-arm64"
}
variable "vm_size_b" {
  type    = string
  default = "Standard_D2als_v7"
}
variable "disk_controller_b" {
  type    = string
  default = "NVMe"
}
variable "image_sku_b" {
  type    = string
  default = "server"
}
