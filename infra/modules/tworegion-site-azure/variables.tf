variable "site" {
  description = "Site letter: a (primary region) or b (second region). Used in every resource name."
  type        = string
  validation {
    condition     = contains(["a", "b"], var.site)
    error_message = "site must be a or b."
  }
}
variable "resource_group_name" {
  description = "Existing, pre-tagged group created outside Terraform (owner/project/ttl/est_usd_per_hour)."
  type        = string
  validation {
    condition     = can(regex("^rg-acr-pathwatch-[ab]-[0-9]{8}$", var.resource_group_name))
    error_message = "Use rg-acr-pathwatch-<a|b>-<yyyymmdd>."
  }
}
variable "location" {
  description = "Region of the resource group (passed from the root's data source)."
  type        = string
}
variable "address_space" {
  description = "Regional /16 from the repo's address plan: 10.10/16 site a, 10.20/16 site b (envs/dev/NETWORKS.md)."
  type        = string
  validation {
    condition     = contains(["10.10.0.0/16", "10.20.0.0/16"], var.address_space)
    error_message = "Only 10.10.0.0/16 or 10.20.0.0/16."
  }
}
variable "vm_size" {
  description = "Small VM size; the free trial allows 4 vCPU per family and region, only v2+ series."
  type        = string
  validation {
    condition     = contains(["Standard_B2pts_v2", "Standard_D2pls_v5", "Standard_D2ps_v5", "Standard_F1als_v7", "Standard_D2als_v7"], var.vm_size)
    error_message = "Pick one of the priced sizes in notes (B2pts_v2, D2pls_v5, D2ps_v5, F1als_v7, D2als_v7)."
  }
}
variable "disk_controller_type" {
  description = "NVMe for v6/v7 sizes (they have no SCSI), SCSI for v2/v5."
  type        = string
  validation {
    condition     = contains(["SCSI", "NVMe"], var.disk_controller_type)
    error_message = "SCSI or NVMe."
  }
}
variable "image_sku" {
  description = "Canonical ubuntu-24_04-lts SKU: server-arm64 for Arm64 sizes (p in the name), server for x86_64."
  type        = string
  validation {
    condition     = contains(["server", "server-arm64"], var.image_sku)
    error_message = "server or server-arm64."
  }
}
variable "admin_username" {
  type    = string
  default = "pathwatch"
}
variable "admin_public_key" {
  description = "OpenSSH public key (never a private key)."
  type        = string
  validation {
    condition     = can(regex("^ssh-(ed25519|rsa) [A-Za-z0-9+/=]+( [^\\n]*)?$", var.admin_public_key))
    error_message = "SSH public key only."
  }
}
variable "operator_cidr" {
  description = "Operator public IPv4 /32; the only SSH source."
  type        = string
  validation {
    condition     = can(cidrnetmask(var.operator_cidr)) && endswith(var.operator_cidr, "/32")
    error_message = "operator_cidr must be a single IPv4 /32."
  }
}
variable "peer_public_ips" {
  description = "The other site's two public IPv4 addresses: [path 1 endpoint, path 2 endpoint]."
  type        = list(string)
  validation {
    condition     = length(var.peer_public_ips) == 2
    error_message = "Exactly two peer addresses (one per path)."
  }
}
variable "public_ip_ids" {
  description = "IDs of this site's two Standard static public IPs, keyed \"1\" (path 1) and \"2\" (path 2)."
  type        = map(string)
  validation {
    condition     = length(setsubtract(["1", "2"], keys(var.public_ip_ids))) == 0
    error_message = "public_ip_ids needs keys \"1\" and \"2\"."
  }
}
variable "bench_tcp_ports" {
  description = "TCP ports the peer's path-1 address may reach (TCP_NODELAY A/B proxy listener); empty = none."
  type        = list(number)
  default     = []
}
variable "wireguard_ports" {
  description = "UDP listen ports of the two tunnels: [path 1, path 2]."
  type        = list(number)
  default     = [51820, 51821]
}
variable "os_disk_type" {
  type    = string
  default = "StandardSSD_LRS"
}
variable "tags" {
  type    = map(string)
  default = {}
}
