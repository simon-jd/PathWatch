output "private_ips" {
  description = "[path 1, path 2] private addresses on the VM NIC."
  value       = local.private_ip
}
output "subnet_gateway" {
  description = "Azure fabric gateway of the NVA subnet (first host)."
  value       = cidrhost(local.subnet, 1)
}
output "subnet_prefix_length" {
  value = tonumber(split("/", local.subnet)[1])
}
output "vm_name" {
  value = azurerm_linux_virtual_machine.this.name
}
output "vm_size" {
  value = azurerm_linux_virtual_machine.this.size
}
output "location" {
  value = var.location
}
output "admin_username" {
  value = var.admin_username
}
